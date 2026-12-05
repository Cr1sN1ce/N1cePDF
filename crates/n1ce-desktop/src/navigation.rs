use crate::{app::N1ceApp, model::rich_selection};
use eframe::egui;
use n1ce_core::{Command, Document, Position, Selection};

#[derive(Default)]
pub(crate) struct Navigation {
    pub open: bool,
    section: usize,
    collapsed: std::collections::HashSet<usize>,
    query: String,
    replacement: String,
    pub page: Option<usize>,
    pub paragraph: Option<u64>,
}

fn matches(document: &Document, query: &str) -> Vec<(Selection, String)> {
    if query.is_empty() {
        return Vec::new();
    }
    let mut hits = Vec::new();
    for p in &document.paragraphs {
        let text = p.text();
        let mut previous = 0;
        let mut offset = 0;
        for (byte, word) in text.match_indices(query) {
            offset += text[previous..byte].chars().count();
            let end = byte + word.len();
            let mut before: Vec<_> = text[..byte].chars().rev().take(20).collect();
            before.reverse();
            let snippet = before
                .into_iter()
                .chain(word.chars())
                .chain(text[end..].chars().take(28))
                .collect();
            let range = Selection {
                anchor: Position {
                    paragraph: p.id,
                    offset,
                },
                focus: Position {
                    paragraph: p.id,
                    offset: offset + word.chars().count(),
                },
            };
            hits.push((range, snippet));
            previous = end;
            offset = range.focus.offset;
        }
    }
    hits
}

impl N1ceApp {
    pub(crate) fn navigation(&mut self, ui: &mut egui::Ui) {
        ui.horizontal_wrapped(|ui| {
            for (i, label) in ["Страницы", "Поиск", "Текст", "Закладки"]
                .iter()
                .enumerate()
            {
                ui.selectable_value(&mut self.navigation.section, i, *label);
            }
        });
        ui.separator();
        match self.navigation.section {
            0 => {
                let count = if self.source_view {
                    self.editor.document.source_pages.len()
                } else {
                    self.plan.as_ref().map_or(0, |p| p.pages.len())
                };
                egui::ScrollArea::vertical().show(ui, |ui| {
                    for page in 0..count {
                        if ui.button(format!("Страница {}", page + 1)).clicked() {
                            self.navigation.page = Some(page);
                        }
                    }
                });
            }
            1 => {
                ui.add(
                    egui::TextEdit::singleline(&mut self.navigation.query).hint_text("Найти текст"),
                );
                ui.add(
                    egui::TextEdit::singleline(&mut self.navigation.replacement)
                        .hint_text("Заменить на"),
                );
                let hits = matches(&self.editor.document, &self.navigation.query);
                ui.label(format!("Совпадений: {}", hits.len()));
                if ui
                    .add_enabled(
                        !self.source_view
                            && !self.navigation.query.is_empty()
                            && hits.iter().any(|(r, _)| *r == self.editor.selection),
                        egui::Button::new("Заменить выделенное"),
                    )
                    .clicked()
                {
                    self.command(Command::Replace {
                        range: self.editor.selection,
                        text: self.navigation.replacement.clone(),
                    });
                    return;
                }
                egui::ScrollArea::vertical().show(ui, |ui| {
                    for (range, snippet) in hits {
                        if ui
                            .selectable_label(range == self.editor.selection, snippet)
                            .clicked()
                        {
                            self.enter_editing();
                            if self.editor.set_selection(range).is_ok() {
                                self.rich.select(rich_selection(range));
                                self.navigation.paragraph = Some(range.focus.paragraph);
                            }
                        }
                    }
                });
            }
            3 => {
                if self.source_info.bookmarks.is_empty() {
                    ui.label("В исходном PDF нет закладок.");
                }
                let mut skip_until = None;
                egui::ScrollArea::vertical().show(ui, |ui| {
                    for (i, (depth, title, page)) in self.source_info.bookmarks.iter().enumerate() {
                        if skip_until.is_some_and(|n| *depth > n) {
                            continue;
                        }
                        skip_until = None;
                        ui.horizontal(|ui| {
                            ui.add_space((*depth).min(12) as f32 * 10.);
                            let children = self
                                .source_info
                                .bookmarks
                                .get(i + 1)
                                .is_some_and(|(d, _, _)| d > depth);
                            if children {
                                let folded = self.navigation.collapsed.contains(&i);
                                if ui.small_button(if folded { "▸" } else { "▾" }).clicked() {
                                    if folded {
                                        self.navigation.collapsed.remove(&i);
                                    } else {
                                        self.navigation.collapsed.insert(i);
                                    }
                                }
                                if self.navigation.collapsed.contains(&i) {
                                    skip_until = Some(*depth);
                                }
                            }
                            if ui
                                .add_enabled(page.is_some(), egui::Button::new(title))
                                .clicked()
                            {
                                self.source_view = true;
                                self.navigation.page = *page;
                            }
                        });
                    }
                });
            }
            _ => {
                if ui.button("Скопировать весь текст").clicked() {
                    ui.ctx().copy_text(self.editor.document.text());
                }
                egui::ScrollArea::vertical().show(ui, |ui| {
                    let mut last = None;
                    for p in &self.editor.document.paragraphs {
                        if p.source_page != last {
                            if let Some(page) = p.source_page {
                                ui.strong(format!("Исходная страница {}", page + 1));
                            }
                            last = p.source_page;
                        }
                        ui.label(p.text());
                    }
                });
            }
        }
    }
    pub(crate) fn find_panel(&mut self) {
        self.navigation.open = true;
        self.navigation.section = 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn romanian_search_returns_character_offsets_and_page_paragraphs() {
        let document = Document::with_text("Ș Înger Înger\nțară Înger");
        let hits = matches(&document, "Înger");
        assert_eq!(hits.len(), 3);
        assert_eq!(hits[0].0.anchor.offset, 2);
        assert_eq!(hits[1].0.anchor.offset, 8);
        assert_ne!(hits[0].0.anchor.paragraph, hits[2].0.anchor.paragraph);
        assert_eq!(document.selected_text(hits[2].0).unwrap(), "Înger");
    }
}
