use crate::{CoreError, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::{BTreeMap, HashSet},
    sync::Arc,
};
use unicode_segmentation::UnicodeSegmentation;

pub const PROJECT_SCHEMA_VERSION: u32 = 1;
pub const IMAGE_CHARACTER: char = '\u{fffc}';

#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub width: f32,
    pub height: f32,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct PageSettings {
    pub width: f32,
    pub height: f32,
    pub margin_left: f32,
    pub margin_right: f32,
    pub margin_top: f32,
    pub margin_bottom: f32,
}

impl Default for PageSettings {
    fn default() -> Self {
        Self {
            width: 595.28,
            height: 841.89,
            margin_left: 51.0,
            margin_right: 51.0,
            margin_top: 51.0,
            margin_bottom: 51.0,
        }
    }
}

impl PageSettings {
    pub fn content_width(&self) -> f32 {
        self.width - self.margin_left - self.margin_right
    }
    pub fn content_height(&self) -> f32 {
        self.height - self.margin_top - self.margin_bottom
    }
    pub fn validate(&self) -> Result<()> {
        if ![
            self.width,
            self.height,
            self.margin_left,
            self.margin_right,
            self.margin_top,
            self.margin_bottom,
        ]
        .iter()
        .all(|v| v.is_finite())
            || self.width <= 0.0
            || self.height <= 0.0
            || self.width > 100_000.0
            || self.height > 100_000.0
            || [
                self.margin_left,
                self.margin_right,
                self.margin_top,
                self.margin_bottom,
            ]
            .iter()
            .any(|v| *v < 0.0)
            || self.content_width() <= 1.0
            || self.content_height() <= 1.0
        {
            return Err(CoreError::InvalidDocument(
                "Invalid page size or margins".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub enum Alignment {
    #[default]
    Left,
    Center,
    Right,
    Justified,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct TextStyle {
    pub font_family: String,
    pub size: f32,
    pub bold: bool,
    pub italic: bool,
    pub underline: bool,
    pub strike: bool,
    pub color: [u8; 4],
    pub link: Option<String>,
}

impl Default for TextStyle {
    fn default() -> Self {
        Self {
            font_family: "Arial".into(),
            size: 12.0,
            bold: false,
            italic: false,
            underline: false,
            strike: false,
            color: [25, 25, 25, 255],
            link: None,
        }
    }
}

impl TextStyle {
    pub fn validate(&self) -> Result<()> {
        if !self.size.is_finite()
            || !(0.5..=4096.0).contains(&self.size)
            || self.font_family.trim().is_empty()
        {
            return Err(CoreError::InvalidDocument(
                "Invalid font family or font size".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct StylePatch {
    pub font_family: Option<String>,
    pub size: Option<f32>,
    pub bold: Option<bool>,
    pub italic: Option<bool>,
    pub underline: Option<bool>,
    pub strike: Option<bool>,
    pub color: Option<[u8; 4]>,
    /// None leaves a link unchanged; Some(None) removes it.
    pub link: Option<Option<String>>,
}

impl StylePatch {
    pub fn apply(&self, style: &mut TextStyle) {
        if let Some(v) = &self.font_family {
            style.font_family = v.clone();
        }
        if let Some(v) = self.size {
            style.size = v;
        }
        if let Some(v) = self.bold {
            style.bold = v;
        }
        if let Some(v) = self.italic {
            style.italic = v;
        }
        if let Some(v) = self.underline {
            style.underline = v;
        }
        if let Some(v) = self.strike {
            style.strike = v;
        }
        if let Some(v) = self.color {
            style.color = v;
        }
        if let Some(v) = &self.link {
            style.link = v.clone();
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ParagraphStyle {
    pub alignment: Alignment,
    pub line_height: f32,
    pub space_before: f32,
    pub space_after: f32,
    pub indent_left: f32,
    pub indent_right: f32,
    pub first_line_indent: f32,
    pub page_break_before: bool,
    pub keep_with_next: bool,
}

impl Default for ParagraphStyle {
    fn default() -> Self {
        Self {
            alignment: Alignment::Left,
            line_height: 1.25,
            space_before: 0.0,
            space_after: 6.0,
            indent_left: 0.0,
            indent_right: 0.0,
            first_line_indent: 0.0,
            page_break_before: false,
            keep_with_next: false,
        }
    }
}

impl ParagraphStyle {
    pub fn validate(&self) -> Result<()> {
        if ![
            self.line_height,
            self.space_before,
            self.space_after,
            self.indent_left,
            self.indent_right,
            self.first_line_indent,
        ]
        .iter()
        .all(|v| v.is_finite())
            || self.line_height <= 0.0
            || self.line_height > 20.0
            || self.space_before < 0.0
            || self.space_after < 0.0
            || self.indent_left < 0.0
            || self.indent_right < 0.0
        {
            return Err(CoreError::InvalidDocument(
                "Invalid paragraph spacing".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct TextRun {
    pub text: String,
    pub style: TextStyle,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub enum ImagePlacement {
    #[default]
    Inline,
    Block,
    WrapLeft,
    WrapRight,
    BehindText,
    InFront,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ImageRef {
    pub id: u64,
    pub asset_id: String,
    pub width: f32,
    pub height: f32,
    pub rotation: f32,
    pub placement: ImagePlacement,
    pub alt: String,
}

impl Default for ImageRef {
    fn default() -> Self {
        Self {
            id: 0,
            asset_id: String::new(),
            width: 180.0,
            height: 120.0,
            rotation: 0.0,
            placement: ImagePlacement::Inline,
            alt: String::new(),
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ImagePatch {
    pub width: Option<f32>,
    pub height: Option<f32>,
    pub rotation: Option<f32>,
    pub placement: Option<ImagePlacement>,
    pub alt: Option<String>,
}

impl ImagePatch {
    pub fn apply(&self, image: &mut ImageRef) {
        if let Some(v) = self.width {
            image.width = v;
        }
        if let Some(v) = self.height {
            image.height = v;
        }
        if let Some(v) = self.rotation {
            image.rotation = v;
        }
        if let Some(v) = self.placement {
            image.placement = v;
        }
        if let Some(v) = &self.alt {
            image.alt = v.clone();
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ImageAsset {
    pub name: String,
    pub mime_type: String,
    /// Stored as an individual ZIP entry, never expanded into JSON numbers.
    #[serde(skip)]
    pub bytes: Vec<u8>,
    pub pixel_width: u32,
    pub pixel_height: u32,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum Inline {
    Text(TextRun),
    Image(ImageRef),
}

impl Inline {
    pub fn char_len(&self) -> usize {
        match self {
            Self::Text(run) => run.text.chars().count(),
            Self::Image(_) => 1,
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Paragraph {
    pub id: u64,
    pub runs: Vec<Inline>,
    pub style: ParagraphStyle,
    pub source_page: Option<usize>,
    pub source_bounds: Option<Rect>,
    /// Starts a new section when present; original paper sizes need not become A4.
    pub page_settings: Option<PageSettings>,
}

impl Paragraph {
    pub fn new(id: u64, text: impl Into<String>) -> Self {
        let text = text.into();
        let runs = if text.is_empty() {
            vec![]
        } else {
            vec![Inline::Text(TextRun {
                text,
                style: TextStyle::default(),
            })]
        };
        Self {
            id,
            runs,
            ..Self::default()
        }
    }
    pub fn text(&self) -> String {
        let mut result = String::new();
        for run in &self.runs {
            match run {
                Inline::Text(run) => result.push_str(&run.text),
                Inline::Image(_) => result.push(IMAGE_CHARACTER),
            }
        }
        result
    }
    pub fn char_len(&self) -> usize {
        self.runs.iter().map(Inline::char_len).sum()
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct PageImportReport {
    pub page_index: usize,
    pub native_chars: usize,
    pub imported_chars: usize,
    pub ocr_chars: usize,
    /// Visible PDF glyphs without usable Unicode, retained as image atoms.
    pub preserved_glyphs: usize,
    pub image_count: usize,
    pub warnings: Vec<String>,
    pub needs_review: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ImportWarning {
    pub page_index: usize,
    pub bounds: Option<Rect>,
    pub message: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct ImportReport {
    pub pages_total: usize,
    pub pages_processed: usize,
    pub pages: Vec<PageImportReport>,
    pub warnings: Vec<String>,
    pub omitted_regions: Vec<ImportWarning>,
}

impl ImportReport {
    pub fn needs_review(&self) -> bool {
        self.pages_processed != self.pages_total
            || !self.warnings.is_empty()
            || !self.omitted_regions.is_empty()
            || self.pages.iter().any(|p| p.needs_review)
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct Position {
    pub paragraph: u64,
    /// Unicode scalar offset, not UTF-8 bytes. Image atoms count as one scalar.
    pub offset: usize,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Selection {
    pub anchor: Position,
    pub focus: Position,
}

impl Selection {
    pub fn caret(at: Position) -> Self {
        Self {
            anchor: at,
            focus: at,
        }
    }
    pub fn is_caret(&self) -> bool {
        self.anchor == self.focus
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Document {
    pub schema_version: u32,
    pub title: String,
    pub page: PageSettings,
    pub paragraphs: Vec<Paragraph>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tables: Vec<crate::Table>,
    /// Immutable binary assets are shared by history snapshots.
    pub assets: BTreeMap<String, Arc<ImageAsset>>,
    #[serde(skip)]
    pub source_pdf: Option<Arc<Vec<u8>>>,
    pub source_pages: Vec<PageSettings>,
    pub import_report: ImportReport,
    pub next_id: u64,
}

impl Default for Document {
    fn default() -> Self {
        Self {
            schema_version: PROJECT_SCHEMA_VERSION,
            title: "Untitled".into(),
            page: PageSettings::default(),
            paragraphs: vec![Paragraph::new(1, "")],
            tables: Vec::new(),
            assets: BTreeMap::new(),
            source_pdf: None,
            source_pages: vec![],
            import_report: ImportReport::default(),
            next_id: 2,
        }
    }
}

impl Document {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn with_text(text: &str) -> Self {
        let mut doc = Self::new();
        doc.paragraphs.clear();
        for line in text.replace("\r\n", "\n").replace('\r', "\n").split('\n') {
            let id = doc.alloc_id();
            doc.paragraphs.push(Paragraph::new(id, line));
        }
        doc
    }

    pub fn alloc_id(&mut self) -> u64 {
        let id = self.next_id;
        self.next_id = self
            .next_id
            .checked_add(1)
            .expect("document ID space exhausted");
        id
    }

    pub fn refresh_next_id(&mut self) {
        let max_id = self
            .paragraphs
            .iter()
            .flat_map(|p| {
                std::iter::once(p.id).chain(p.runs.iter().filter_map(|r| match r {
                    Inline::Image(i) => Some(i.id),
                    _ => None,
                }))
            })
            .max()
            .unwrap_or(0);
        self.next_id = self.next_id.max(max_id.saturating_add(1));
    }

    pub fn paragraph(&self, id: u64) -> Option<&Paragraph> {
        self.paragraphs.iter().find(|p| p.id == id)
    }

    pub fn paragraph_mut(&mut self, id: u64) -> Option<&mut Paragraph> {
        self.paragraphs.iter_mut().find(|p| p.id == id)
    }

    pub fn paragraph_text(&self, id: u64) -> Option<String> {
        self.paragraph(id).map(Paragraph::text)
    }

    pub fn text(&self) -> String {
        self.paragraphs
            .iter()
            .map(Paragraph::text)
            .collect::<Vec<_>>()
            .join("\n")
    }

    pub fn first_position(&self) -> Position {
        Position {
            paragraph: self.paragraphs.first().map_or(0, |p| p.id),
            offset: 0,
        }
    }

    pub fn last_position(&self) -> Position {
        self.paragraphs
            .last()
            .map_or_else(Position::default, |p| Position {
                paragraph: p.id,
                offset: p.char_len(),
            })
    }

    pub fn validate_position(&self, position: Position) -> Result<usize> {
        let index = self
            .paragraphs
            .iter()
            .position(|p| p.id == position.paragraph)
            .ok_or(CoreError::MissingParagraph(position.paragraph))?;
        if position.offset > self.paragraphs[index].char_len() {
            return Err(CoreError::InvalidPosition(format!(
                "{} exceeds paragraph {}",
                position.offset, position.paragraph
            )));
        }
        Ok(index)
    }

    pub fn ordered_selection(&self, selection: Selection) -> Result<(Position, Position)> {
        let a = self.validate_position(selection.anchor)?;
        let b = self.validate_position(selection.focus)?;
        if (a, selection.anchor.offset) <= (b, selection.focus.offset) {
            Ok((selection.anchor, selection.focus))
        } else {
            Ok((selection.focus, selection.anchor))
        }
    }

    pub fn style_at(&self, at: Position) -> TextStyle {
        let Some(paragraph) = self.paragraph(at.paragraph) else {
            return TextStyle::default();
        };
        let mut offset = 0;
        let mut last = TextStyle::default();
        for run in &paragraph.runs {
            if let Inline::Text(text) = run {
                last = text.style.clone();
                if at.offset < offset + run.char_len() {
                    return last;
                }
            }
            offset += run.char_len();
        }
        last
    }

    /// Previous user-visible character boundary, crossing paragraph boundaries.
    pub fn previous_grapheme(&self, at: Position) -> Result<Position> {
        let index = self.validate_position(at)?;
        if at.offset == 0 {
            return Ok(if index == 0 {
                at
            } else {
                let p = &self.paragraphs[index - 1];
                Position {
                    paragraph: p.id,
                    offset: p.char_len(),
                }
            });
        }
        let text = self.paragraphs[index].text();
        let mut count = 0;
        let mut previous = 0;
        for grapheme in text.graphemes(true) {
            let next = count + grapheme.chars().count();
            if next >= at.offset {
                return Ok(Position {
                    offset: count,
                    ..at
                });
            }
            previous = count;
            count = next;
        }
        Ok(Position {
            offset: previous,
            ..at
        })
    }

    pub fn next_grapheme(&self, at: Position) -> Result<Position> {
        let index = self.validate_position(at)?;
        let text = self.paragraphs[index].text();
        if at.offset == text.chars().count() {
            return Ok(self.paragraphs.get(index + 1).map_or(at, |p| Position {
                paragraph: p.id,
                offset: 0,
            }));
        }
        let mut count = 0;
        for grapheme in text.graphemes(true) {
            count += grapheme.chars().count();
            if count > at.offset {
                return Ok(Position {
                    offset: count,
                    ..at
                });
            }
        }
        Ok(at)
    }

    pub fn image(&self, id: u64) -> Option<&ImageRef> {
        self.paragraphs
            .iter()
            .flat_map(|p| &p.runs)
            .find_map(|r| match r {
                Inline::Image(image) if image.id == id => Some(image),
                _ => None,
            })
    }

    pub fn image_position(&self, id: u64) -> Option<Position> {
        for paragraph in &self.paragraphs {
            let mut offset = 0;
            for run in &paragraph.runs {
                if matches!(run, Inline::Image(image) if image.id == id) {
                    return Some(Position {
                        paragraph: paragraph.id,
                        offset,
                    });
                }
                offset += run.char_len();
            }
        }
        None
    }

    pub fn validate(&self) -> Result<()> {
        if self.schema_version != PROJECT_SCHEMA_VERSION {
            return Err(CoreError::UnsupportedVersion(self.schema_version));
        }
        self.page.validate()?;
        if self.paragraphs.is_empty() {
            return Err(CoreError::InvalidDocument(
                "Document must contain a paragraph".into(),
            ));
        }
        let mut ids = HashSet::new();
        let mut max_id = 0;
        for paragraph in &self.paragraphs {
            if paragraph.id == 0 || !ids.insert(paragraph.id) {
                return Err(CoreError::InvalidDocument(
                    "Duplicate or zero paragraph ID".into(),
                ));
            }
            max_id = max_id.max(paragraph.id);
            paragraph.style.validate()?;
            if let Some(page) = &paragraph.page_settings {
                page.validate()?;
            }
            if let Some(rect) = paragraph.source_bounds
                && (![rect.x, rect.y, rect.width, rect.height]
                    .iter()
                    .all(|v| v.is_finite())
                    || rect.width < 0.0
                    || rect.height < 0.0)
            {
                return Err(CoreError::InvalidDocument(
                    "Invalid source rectangle".into(),
                ));
            }
            for run in &paragraph.runs {
                match run {
                    Inline::Text(run) => {
                        run.style.validate()?;
                        if run.text.contains('\r') {
                            return Err(CoreError::InvalidDocument(
                                "Paragraph text contains an unnormalised carriage return".into(),
                            ));
                        }
                    }
                    Inline::Image(image) => {
                        if image.id == 0 || !ids.insert(image.id) {
                            return Err(CoreError::InvalidDocument(
                                "Duplicate or zero image ID".into(),
                            ));
                        }
                        max_id = max_id.max(image.id);
                        if !self.assets.contains_key(&image.asset_id) {
                            return Err(CoreError::MissingAsset(image.asset_id.clone()));
                        }
                        if ![image.width, image.height, image.rotation]
                            .iter()
                            .all(|v| v.is_finite())
                            || image.width <= 0.0
                            || image.height <= 0.0
                            || image.width > 100_000.0
                            || image.height > 100_000.0
                        {
                            return Err(CoreError::InvalidDocument(
                                "Invalid image dimensions".into(),
                            ));
                        }
                    }
                }
            }
        }
        for asset in self.assets.values() {
            if asset.bytes.is_empty()
                || asset.pixel_width == 0
                || asset.pixel_height == 0
                || !asset.mime_type.starts_with("image/")
            {
                return Err(CoreError::InvalidDocument(
                    "Empty or invalid image asset".into(),
                ));
            }
        }
        if self.next_id <= max_id || self.next_id == u64::MAX {
            return Err(CoreError::InvalidDocument("Invalid next object ID".into()));
        }
        for page in &self.source_pages {
            page.validate()?;
        }
        self.validate_tables()?;
        Ok(())
    }
}
