//! Adapter only: the authoritative document and undo history stay in n1ce-core.
use egui_richedit::{Edit, Fragment, Mark, Model, Position, Property, Value};
use n1ce_core::{Command, Editor, Inline, Selection, StylePatch, TextStyle};

pub fn core_position(position: &Position<u64>) -> n1ce_core::Position {
    n1ce_core::Position {
        paragraph: position.paragraph,
        offset: position.offset,
    }
}

pub fn rich_position(position: n1ce_core::Position) -> Position<u64> {
    Position::new(position.paragraph, position.offset)
}

pub fn core_selection(selection: &egui_richedit::Selection<u64>) -> Selection {
    Selection {
        anchor: core_position(&selection.anchor),
        focus: core_position(&selection.focus),
    }
}

pub fn rich_selection(selection: Selection) -> egui_richedit::Selection<u64> {
    egui_richedit::Selection {
        anchor: rich_position(selection.anchor),
        focus: rich_position(selection.focus),
    }
}

pub struct EditorModel<'a> {
    pub editor: &'a mut Editor,
    pub error: &'a mut Option<String>,
}

impl EditorModel<'_> {
    fn styles(&self, from: &Position<u64>, to: &Position<u64>) -> Vec<TextStyle> {
        let document = &self.editor.document;
        let Ok((start, end)) = document.ordered_selection(Selection {
            anchor: core_position(from),
            focus: core_position(to),
        }) else {
            return vec![];
        };
        if start == end {
            return vec![self.editor.typing_style.clone()];
        }
        let mut inside = false;
        let mut styles = Vec::new();
        for paragraph in &document.paragraphs {
            if paragraph.id == start.paragraph {
                inside = true;
            }
            if !inside {
                continue;
            }
            let from = if paragraph.id == start.paragraph {
                start.offset
            } else {
                0
            };
            let to = if paragraph.id == end.paragraph {
                end.offset
            } else {
                paragraph.char_len()
            };
            let mut offset = 0;
            for inline in &paragraph.runs {
                let next = offset + inline.char_len();
                if next > from
                    && offset < to
                    && let Inline::Text(run) = inline
                {
                    styles.push(run.style.clone());
                }
                offset = next;
            }
            if paragraph.id == end.paragraph {
                break;
            }
        }
        styles
    }
}

impl Model for EditorModel<'_> {
    type Paragraph = u64;

    fn text(&self, paragraph: &u64) -> Option<String> {
        self.editor.document.paragraph_text(*paragraph)
    }

    fn next(&self, paragraph: &u64) -> Option<u64> {
        let paragraphs = &self.editor.document.paragraphs;
        let index = paragraphs.iter().position(|item| item.id == *paragraph)?;
        paragraphs.get(index + 1).map(|item| item.id)
    }

    fn previous(&self, paragraph: &u64) -> Option<u64> {
        let paragraphs = &self.editor.document.paragraphs;
        let index = paragraphs.iter().position(|item| item.id == *paragraph)?;
        paragraphs.get(index.checked_sub(1)?).map(|item| item.id)
    }

    fn first(&self) -> Option<u64> {
        self.editor.document.paragraphs.first().map(|item| item.id)
    }
    fn last(&self) -> Option<u64> {
        self.editor.document.paragraphs.last().map(|item| item.id)
    }

    fn marked(&self, from: &Position<u64>, to: &Position<u64>, mark: Mark) -> Option<bool> {
        let styles = self.styles(from, to);
        let selected = |style: &TextStyle| match mark {
            Mark::Bold => style.bold,
            Mark::Italic => style.italic,
            Mark::Underline => style.underline,
            Mark::Strike => style.strike,
        };
        let value = styles.first().map(selected)?;
        styles
            .iter()
            .all(|style| selected(style) == value)
            .then_some(value)
    }

    fn value(&self, from: &Position<u64>, to: &Position<u64>, property: Property) -> Option<Value> {
        let styles = self.styles(from, to);
        let selected = |style: &TextStyle| match property {
            Property::Family => Value::Family(style.font_family.clone()),
            Property::Size => Value::Size((style.size * 20.0).round() as u32),
        };
        let value = styles.first().map(selected)?;
        styles
            .iter()
            .all(|style| selected(style) == value)
            .then_some(value)
    }

    fn fragment(&self, from: &Position<u64>, to: &Position<u64>) -> Option<Fragment> {
        self.editor
            .document
            .copy_range(Selection {
                anchor: core_position(from),
                focus: core_position(to),
            })
            .ok()
            .map(Fragment::new)
    }

    fn paste_fragment(
        &mut self,
        at: &Position<u64>,
        fragment: &Fragment,
        new_step: bool,
    ) -> Option<Position<u64>> {
        let fragment = fragment.get::<n1ce_core::DocumentFragment>()?;
        match self.editor.paste_fragment_grouped(
            Selection::caret(core_position(at)),
            fragment,
            new_step,
        ) {
            Ok(position) => Some(rich_position(position)),
            Err(error) => {
                *self.error = Some(format!("Не удалось вставить содержимое: {error}"));
                None
            }
        }
    }

    fn apply(&mut self, edit: Edit<'_, u64>, new_step: bool) -> Option<Position<u64>> {
        let command = match edit {
            Edit::Replace { from, to, text } => Command::ReplaceInline {
                range: Selection {
                    anchor: core_position(&from),
                    focus: core_position(&to),
                },
                text: text.to_owned(),
            },
            Edit::Split { at } => Command::Split {
                at: core_position(&at),
            },
            Edit::Format { from, to, mark, on } => {
                let mut patch = StylePatch::default();
                match mark {
                    Mark::Bold => patch.bold = Some(on),
                    Mark::Italic => patch.italic = Some(on),
                    Mark::Underline => patch.underline = Some(on),
                    Mark::Strike => patch.strike = Some(on),
                }
                Command::Format {
                    range: Selection {
                        anchor: core_position(&from),
                        focus: core_position(&to),
                    },
                    patch,
                }
            }
            Edit::Set { from, to, value } => {
                let patch = match value {
                    Value::Family(family) => StylePatch {
                        font_family: Some(family),
                        ..StylePatch::default()
                    },
                    Value::Size(size) => StylePatch {
                        size: Some(size as f32 / 20.0),
                        ..StylePatch::default()
                    },
                };
                Command::Format {
                    range: Selection {
                        anchor: core_position(&from),
                        focus: core_position(&to),
                    },
                    patch,
                }
            }
        };
        match self.editor.execute_grouped(command, new_step) {
            Ok(at) => Some(rich_position(at)),
            Err(error) => {
                *self.error = Some(format!("Изменение не выполнено: {error}"));
                None
            }
        }
    }
}
