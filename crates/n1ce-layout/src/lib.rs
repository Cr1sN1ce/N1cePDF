//! Shared page layout for the editor and searchable PDF export.
//!
//! Coordinates use PDF points with a top-left origin. A single paragraph galley
//! can span pages: its rows retain their logical character order, allowing one
//! caret and selection to cross page boundaries without splitting the model.

mod flow;
mod fonts;

use egui::{Galley, Pos2, Rect, Vec2};
use egui_richedit::OffsetMap;
use n1ce_core::{ImagePlacement, PageSettings, TextStyle};
use std::sync::Arc;

pub use flow::layout_document;
pub use fonts::{font_data, font_families, install_fonts, resolve_font_key};

pub const PAGE_GAP: f32 = 24.0;
pub const CANVAS_MARGIN: f32 = 24.0;

#[derive(Clone, Debug)]
pub struct LayoutPage {
    pub index: usize,
    pub rect: Rect,
    pub settings: PageSettings,
}

#[derive(Clone, Debug)]
pub struct LaidParagraph {
    pub id: u64,
    pub galley: Arc<Galley>,
    pub map: OffsetMap,
    pub origin: Pos2,
    pub hit_bounds: Option<Rect>,
}

#[derive(Clone, Debug)]
pub struct PlacedImage {
    pub page: usize,
    pub image_id: u64,
    pub paragraph: u64,
    pub offset: usize,
    pub asset_id: String,
    /// Absolute canvas coordinates; subtract the page's rect.min for export.
    pub rect: Rect,
    pub rotation: f32,
    pub placement: ImagePlacement,
}

#[derive(Clone, Debug)]
pub struct PlacedText {
    pub page: usize,
    /// Page-local coordinates; baseline grows downwards from the paper top.
    pub x: f32,
    pub baseline: f32,
    /// Advance measured by the same font layout used on screen.
    pub width: f32,
    pub text: String,
    pub style: TextStyle,
    pub font_key: String,
}

#[derive(Clone, Debug)]
pub struct PlacedCell {
    pub page: usize,
    pub rect: Rect,
}

#[derive(Clone, Debug, Default)]
pub struct LayoutPlan {
    pub pages: Vec<LayoutPage>,
    pub paragraphs: Vec<LaidParagraph>,
    pub images: Vec<PlacedImage>,
    pub text: Vec<PlacedText>,
    pub table_cells: Vec<PlacedCell>,
    pub size: Vec2,
    pub warnings: Vec<String>,
}
