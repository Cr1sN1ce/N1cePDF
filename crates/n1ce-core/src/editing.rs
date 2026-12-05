use crate::*;
use std::collections::{BTreeMap, VecDeque};
use std::sync::Arc;

#[derive(Clone, Debug)]
pub enum Command {
    /// Plain-text replacement; newlines create paragraphs.
    Replace {
        range: Selection,
        text: String,
    },
    /// Rich-editor replacement; newlines are soft line breaks within a paragraph.
    ReplaceInline {
        range: Selection,
        text: String,
    },
    Split {
        at: Position,
    },
    Format {
        range: Selection,
        patch: StylePatch,
    },
    SetParagraphStyle {
        paragraphs: Vec<u64>,
        style: ParagraphStyle,
    },
    InsertImage {
        at: Position,
        image: ImageRef,
    },
    UpdateImage {
        id: u64,
        patch: ImagePatch,
    },
    MoveImage {
        id: u64,
        to: Position,
    },
    DeleteImage {
        id: u64,
    },
    SetPage(PageSettings),
}

impl Command {
    fn label(&self) -> &'static str {
        match self {
            Self::Replace { .. } | Self::ReplaceInline { .. } => "Edit text",
            Self::Split { .. } => "Split paragraph",
            Self::Format { .. } => "Format text",
            Self::SetParagraphStyle { .. } => "Format paragraph",
            Self::InsertImage { .. } => "Insert image",
            Self::UpdateImage { .. } => "Format image",
            Self::MoveImage { .. } => "Move image",
            Self::DeleteImage { .. } => "Delete image",
            Self::SetPage(_) => "Page settings",
        }
    }
}

/// Rich clipboard fragments retain formatting and images. Pasted instances get
/// fresh object IDs while immutable pixel data remains shared.
#[derive(Clone, Debug)]
pub struct DocumentFragment {
    pub paragraphs: Vec<Paragraph>,
    pub assets: BTreeMap<String, Arc<ImageAsset>>,
}

fn byte_offset(text: &str, characters: usize) -> usize {
    text.char_indices()
        .nth(characters)
        .map_or(text.len(), |(offset, _)| offset)
}

fn split_runs(runs: &[Inline], offset: usize) -> (Vec<Inline>, Vec<Inline>) {
    let mut before = vec![];
    let mut after = vec![];
    let mut consumed = 0;
    for run in runs {
        let length = run.char_len();
        if consumed + length <= offset {
            before.push(run.clone());
        } else if consumed >= offset {
            after.push(run.clone());
        } else {
            // An image is one atom and has no interior character boundary.
            if let Inline::Text(text) = run {
                let cut = byte_offset(&text.text, offset - consumed);
                if cut > 0 {
                    before.push(Inline::Text(TextRun {
                        text: text.text[..cut].into(),
                        style: text.style.clone(),
                    }));
                }
                if cut < text.text.len() {
                    after.push(Inline::Text(TextRun {
                        text: text.text[cut..].into(),
                        style: text.style.clone(),
                    }));
                }
            }
        }
        consumed += length;
    }
    (before, after)
}

fn normalise_runs(runs: Vec<Inline>) -> Vec<Inline> {
    let mut normalised: Vec<Inline> = vec![];
    for run in runs {
        if let Inline::Text(text) = &run {
            if text.text.is_empty() {
                continue;
            }
            if let Some(Inline::Text(previous)) = normalised.last_mut()
                && previous.style == text.style
            {
                previous.text.push_str(&text.text);
                continue;
            }
        }
        normalised.push(run);
    }
    normalised
}

impl Document {
    pub fn replace_range(
        &mut self,
        range: Selection,
        text: &str,
        style: Option<TextStyle>,
    ) -> Result<Position> {
        self.replace_text(range, text, style, true)
    }

    pub fn replace_inline(
        &mut self,
        range: Selection,
        text: &str,
        style: Option<TextStyle>,
    ) -> Result<Position> {
        self.replace_text(range, text, style, false)
    }

    fn replace_text(
        &mut self,
        range: Selection,
        text: &str,
        style: Option<TextStyle>,
        paragraph_breaks: bool,
    ) -> Result<Position> {
        let (start, end) = self.ordered_selection(range)?;
        let first_index = self.validate_position(start)?;
        let last_index = self.validate_position(end)?;
        let first = self.paragraphs[first_index].clone();
        let last = self.paragraphs[last_index].clone();
        let (prefix, _) = split_runs(&first.runs, start.offset);
        let (_, suffix) = split_runs(&last.runs, end.offset);
        let style = style.unwrap_or_else(|| self.style_at(start));
        style.validate()?;
        let text = text.replace("\r\n", "\n").replace('\r', "\n");
        let lines: Vec<&str> = if paragraph_breaks && self.table_for(start.paragraph).is_none() {
            text.split('\n').collect()
        } else {
            vec![&text]
        };
        let mut replacements = Vec::with_capacity(lines.len());
        for (index, line) in lines.iter().enumerate() {
            let is_first = index == 0;
            let is_last = index == lines.len() - 1;
            let mut paragraph = if is_first {
                first.clone()
            } else if is_last && first_index != last_index {
                last.clone()
            } else {
                Paragraph {
                    id: self.alloc_id(),
                    style: first.style.clone(),
                    ..Paragraph::default()
                }
            };
            if !is_first && !(is_last && first_index != last_index) {
                paragraph.style.page_break_before = false;
                paragraph.page_settings = None;
            }
            let mut runs = if is_first { prefix.clone() } else { vec![] };
            if !line.is_empty() {
                runs.push(Inline::Text(TextRun {
                    text: (*line).into(),
                    style: style.clone(),
                }));
            }
            if is_last {
                runs.extend(suffix.clone());
            }
            paragraph.runs = normalise_runs(runs);
            replacements.push(paragraph);
        }
        let caret = Position {
            paragraph: replacements.last().expect("split always yields a line").id,
            offset: lines.last().unwrap().chars().count()
                + if lines.len() == 1 { start.offset } else { 0 },
        };
        self.paragraphs
            .splice(first_index..=last_index, replacements);
        Ok(caret)
    }

    pub fn split_paragraph(&mut self, at: Position) -> Result<Position> {
        self.replace_range(Selection::caret(at), "\n", None)
    }

    pub fn format_range(&mut self, range: Selection, patch: &StylePatch) -> Result<()> {
        let (start, end) = self.ordered_selection(range)?;
        let first = self.validate_position(start)?;
        let last = self.validate_position(end)?;
        for (index, paragraph) in self
            .paragraphs
            .iter_mut()
            .enumerate()
            .take(last + 1)
            .skip(first)
        {
            let from = if index == first { start.offset } else { 0 };
            let to = if index == last {
                end.offset
            } else {
                paragraph.char_len()
            };
            let (before_to, after) = split_runs(&paragraph.runs, to);
            let (before, mut selected) = split_runs(&before_to, from);
            for run in &mut selected {
                if let Inline::Text(run) = run {
                    patch.apply(&mut run.style);
                    run.style.validate()?;
                }
            }
            paragraph.runs =
                normalise_runs(before.into_iter().chain(selected).chain(after).collect());
        }
        Ok(())
    }

    pub fn selected_text(&self, range: Selection) -> Result<String> {
        let fragment = self.copy_range(range)?;
        Ok(fragment
            .paragraphs
            .iter()
            .map(Paragraph::text)
            .collect::<Vec<_>>()
            .join("\n"))
    }

    pub fn copy_range(&self, range: Selection) -> Result<DocumentFragment> {
        let (start, end) = self.ordered_selection(range)?;
        let first = self.validate_position(start)?;
        let last = self.validate_position(end)?;
        let mut paragraphs = vec![];
        let mut assets = BTreeMap::new();
        for index in first..=last {
            let mut paragraph = self.paragraphs[index].clone();
            let from = if index == first { start.offset } else { 0 };
            let to = if index == last {
                end.offset
            } else {
                paragraph.char_len()
            };
            let (before, _) = split_runs(&paragraph.runs, to);
            let (_, selected) = split_runs(&before, from);
            paragraph.runs = selected;
            for run in &paragraph.runs {
                if let Inline::Image(image) = run
                    && let Some(asset) = self.assets.get(&image.asset_id)
                {
                    assets.insert(image.asset_id.clone(), asset.clone());
                }
            }
            paragraphs.push(paragraph);
        }
        Ok(DocumentFragment { paragraphs, assets })
    }

    pub fn replace_fragment(
        &mut self,
        range: Selection,
        fragment: &DocumentFragment,
    ) -> Result<Position> {
        if fragment.paragraphs.is_empty() {
            return self.replace_range(range, "", None);
        }
        let (start, end) = self.ordered_selection(range)?;
        let first_index = self.validate_position(start)?;
        let last_index = self.validate_position(end)?;
        let first = self.paragraphs[first_index].clone();
        let last = self.paragraphs[last_index].clone();
        let (prefix, _) = split_runs(&first.runs, start.offset);
        let (_, suffix) = split_runs(&last.runs, end.offset);
        let mut assets = BTreeMap::new();
        for (key, asset) in &fragment.assets {
            let new_key = if self
                .assets
                .get(key)
                .is_some_and(|existing| existing != asset)
            {
                format!("asset-{}", self.alloc_id())
            } else {
                key.clone()
            };
            self.assets.insert(new_key.clone(), asset.clone());
            assets.insert(key.clone(), new_key);
        }
        let mut paragraphs = fragment.paragraphs.clone();
        let last_length = paragraphs.last().unwrap().char_len();
        let paragraph_count = paragraphs.len();
        for (index, paragraph) in paragraphs.iter_mut().enumerate() {
            paragraph.id = if index == 0 {
                first.id
            } else {
                self.alloc_id()
            };
            paragraph.source_page = None;
            paragraph.source_bounds = None;
            paragraph.page_settings = None;
            paragraph.style.page_break_before = false;
            for run in &mut paragraph.runs {
                if let Inline::Image(image) = run {
                    image.id = self.alloc_id();
                    image.asset_id = assets
                        .get(&image.asset_id)
                        .ok_or_else(|| CoreError::MissingAsset(image.asset_id.clone()))?
                        .clone();
                }
            }
        }
        paragraphs[0].runs = normalise_runs(
            prefix
                .into_iter()
                .chain(paragraphs[0].runs.clone())
                .collect(),
        );
        paragraphs[0].style = first.style;
        paragraphs[0].page_settings = first.page_settings;
        let last_para = paragraphs.last_mut().unwrap();
        let caret = Position {
            paragraph: last_para.id,
            offset: last_length
                + if paragraph_count == 1 {
                    start.offset
                } else {
                    0
                },
        };
        last_para.runs = normalise_runs(last_para.runs.clone().into_iter().chain(suffix).collect());
        self.paragraphs.splice(first_index..=last_index, paragraphs);
        Ok(caret)
    }

    pub fn insert_image(&mut self, at: Position, mut image: ImageRef) -> Result<Position> {
        let index = self.validate_position(at)?;
        if !self.assets.contains_key(&image.asset_id) {
            return Err(CoreError::MissingAsset(image.asset_id));
        }
        if image.id == 0 {
            image.id = self.alloc_id();
        } else if self.paragraph(image.id).is_some() || self.image(image.id).is_some() {
            return Err(CoreError::InvalidDocument("Image ID already exists".into()));
        } else {
            self.next_id = self.next_id.max(image.id.saturating_add(1));
        }
        let (mut before, after) = split_runs(&self.paragraphs[index].runs, at.offset);
        before.push(Inline::Image(image));
        before.extend(after);
        self.paragraphs[index].runs = normalise_runs(before);
        Ok(Position {
            offset: at.offset + 1,
            ..at
        })
    }

    pub fn update_image(&mut self, id: u64, patch: &ImagePatch) -> Result<()> {
        for paragraph in &mut self.paragraphs {
            for run in &mut paragraph.runs {
                if let Inline::Image(image) = run
                    && image.id == id
                {
                    patch.apply(image);
                    return Ok(());
                }
            }
        }
        Err(CoreError::MissingImage(id))
    }

    pub fn remove_image(&mut self, id: u64) -> Result<(Position, ImageRef)> {
        for paragraph in &mut self.paragraphs {
            let mut offset = 0;
            for index in 0..paragraph.runs.len() {
                if matches!(&paragraph.runs[index], Inline::Image(image) if image.id == id) {
                    let Inline::Image(image) = paragraph.runs.remove(index) else {
                        unreachable!()
                    };
                    paragraph.runs = normalise_runs(std::mem::take(&mut paragraph.runs));
                    return Ok((
                        Position {
                            paragraph: paragraph.id,
                            offset,
                        },
                        image,
                    ));
                }
                offset += paragraph.runs[index].char_len();
            }
        }
        Err(CoreError::MissingImage(id))
    }

    pub fn move_image(&mut self, id: u64, mut to: Position) -> Result<Position> {
        self.validate_position(to)?;
        let (from, image) = self.remove_image(id)?;
        if from.paragraph == to.paragraph && from.offset < to.offset {
            to.offset -= 1;
        }
        self.insert_image(to, image)
    }
}

#[derive(Clone)]
struct Snapshot {
    document: Document,
    selection: Selection,
    typing_style: TextStyle,
    revision: u64,
}

struct HistoryEntry {
    snapshot: Snapshot,
    label: String,
}

/// One transaction history for text, objects, page settings and rich formatting.
/// Failed commands work on a candidate copy and cannot destroy the current draft.
pub struct Editor {
    pub document: Document,
    pub selection: Selection,
    pub typing_style: TextStyle,
    past: VecDeque<HistoryEntry>,
    future: Vec<HistoryEntry>,
    revision: u64,
    clean_revision: u64,
    next_revision: u64,
    group_label: Option<String>,
    max_history_steps: usize,
}

impl Default for Editor {
    fn default() -> Self {
        Self::new(Document::new()).expect("default document is valid")
    }
}

impl Editor {
    pub fn new(document: Document) -> Result<Self> {
        document.validate()?;
        let selection = Selection::caret(document.first_position());
        let typing_style = document.style_at(selection.focus);
        Ok(Self {
            document,
            selection,
            typing_style,
            past: VecDeque::new(),
            future: vec![],
            revision: 0,
            clean_revision: 0,
            next_revision: 1,
            group_label: None,
            max_history_steps: 128,
        })
    }

    fn snapshot(&self) -> Snapshot {
        Snapshot {
            document: self.document.clone(),
            selection: self.selection,
            typing_style: self.typing_style.clone(),
            revision: self.revision,
        }
    }

    fn restore(&mut self, snapshot: Snapshot) {
        self.document = snapshot.document;
        self.selection = snapshot.selection;
        self.typing_style = snapshot.typing_style;
        self.revision = snapshot.revision;
        self.group_label = None;
    }

    pub fn set_selection(&mut self, selection: Selection) -> Result<()> {
        self.document.ordered_selection(selection)?;
        if self.selection != selection {
            self.end_group();
            self.typing_style = self.document.style_at(selection.focus);
        }
        self.selection = selection;
        Ok(())
    }

    pub fn transact<T>(
        &mut self,
        label: impl Into<String>,
        change: impl FnOnce(&mut Document) -> Result<T>,
    ) -> Result<T> {
        self.transact_grouped(label, true, change)
    }

    pub fn transact_grouped<T>(
        &mut self,
        label: impl Into<String>,
        new_step: bool,
        change: impl FnOnce(&mut Document) -> Result<T>,
    ) -> Result<T> {
        let label = label.into();
        let mut candidate = self.document.clone();
        let result = change(&mut candidate)?;
        candidate.validate()?;
        if candidate == self.document {
            return Ok(result);
        }
        // A single rich paste can contain Replace, Split and another Replace.
        // Explicit continuation belongs to the same undo step across command kinds.
        if new_step || self.past.is_empty() || self.group_label.is_none() {
            self.past.push_back(HistoryEntry {
                snapshot: self.snapshot(),
                label: label.clone(),
            });
            while self.past.len() > self.max_history_steps {
                self.past.pop_front();
            }
        }
        self.document = candidate;
        if self.document.ordered_selection(self.selection).is_err() {
            self.selection = Selection::caret(self.document.first_position());
        }
        self.future.clear();
        self.revision = self.next_revision;
        self.next_revision += 1;
        self.group_label = Some(label);
        Ok(result)
    }

    pub fn execute(&mut self, command: Command) -> Result<Position> {
        self.execute_grouped(command, true)
    }

    pub fn execute_grouped(&mut self, command: Command, new_step: bool) -> Result<Position> {
        let label = command.label();
        if let Command::Format { range, patch } = &command
            && range.is_caret()
        {
            self.document.ordered_selection(*range)?;
            let mut style = self.typing_style.clone();
            patch.apply(&mut style);
            style.validate()?;
            self.typing_style = style;
            return Ok(range.focus);
        }
        let original_selection = self.selection;
        let typing_style = self.typing_style.clone();
        let is_format = matches!(
            command,
            Command::Format { .. } | Command::SetParagraphStyle { .. }
        );
        let caret = self.transact_grouped(label, new_step, |document| match command {
            Command::Replace { range, text } => {
                document.replace_range(range, &text, Some(typing_style))
            }
            Command::ReplaceInline { range, text } => {
                document.replace_inline(range, &text, Some(typing_style))
            }
            Command::Split { at } => document.split_paragraph(at),
            Command::Format { range, patch } => {
                document.format_range(range, &patch)?;
                Ok(range.focus)
            }
            Command::SetParagraphStyle { paragraphs, style } => {
                style.validate()?;
                for id in paragraphs {
                    document
                        .paragraph_mut(id)
                        .ok_or(CoreError::MissingParagraph(id))?
                        .style = style.clone();
                }
                Ok(original_selection.focus)
            }
            Command::InsertImage { at, image } => document.insert_image(at, image),
            Command::UpdateImage { id, patch } => {
                document.update_image(id, &patch)?;
                Ok(document.image_position(id).unwrap())
            }
            Command::MoveImage { id, to } => document.move_image(id, to),
            Command::DeleteImage { id } => document.remove_image(id).map(|(at, _)| at),
            Command::SetPage(settings) => {
                settings.validate()?;
                document.page = settings;
                Ok(original_selection.focus)
            }
        })?;
        if !is_format {
            self.selection = Selection::caret(caret);
        }
        Ok(caret)
    }

    pub fn paste_fragment(
        &mut self,
        range: Selection,
        fragment: &DocumentFragment,
    ) -> Result<Position> {
        self.paste_fragment_grouped(range, fragment, true)
    }

    pub fn paste_fragment_grouped(
        &mut self,
        range: Selection,
        fragment: &DocumentFragment,
        new_step: bool,
    ) -> Result<Position> {
        let at = self.transact_grouped("Paste", new_step, |document| {
            document.replace_fragment(range, fragment)
        })?;
        self.selection = Selection::caret(at);
        Ok(at)
    }

    pub fn end_group(&mut self) {
        self.group_label = None;
    }
    pub fn can_undo(&self) -> bool {
        !self.past.is_empty()
    }
    pub fn can_redo(&self) -> bool {
        !self.future.is_empty()
    }
    pub fn undo_label(&self) -> Option<&str> {
        self.past.back().map(|e| e.label.as_str())
    }
    pub fn redo_label(&self) -> Option<&str> {
        self.future.last().map(|e| e.label.as_str())
    }
    pub fn is_dirty(&self) -> bool {
        self.revision != self.clean_revision
    }
    pub fn set_clean(&mut self) {
        self.clean_revision = self.revision;
        self.end_group();
    }

    pub fn undo(&mut self) -> bool {
        let Some(entry) = self.past.pop_back() else {
            return false;
        };
        self.future.push(HistoryEntry {
            snapshot: self.snapshot(),
            label: entry.label,
        });
        self.restore(entry.snapshot);
        true
    }

    pub fn redo(&mut self) -> bool {
        let Some(entry) = self.future.pop() else {
            return false;
        };
        self.past.push_back(HistoryEntry {
            snapshot: self.snapshot(),
            label: entry.label,
        });
        self.restore(entry.snapshot);
        true
    }
}
