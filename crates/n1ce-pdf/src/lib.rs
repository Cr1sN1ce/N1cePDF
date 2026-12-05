//! PDF is an input/output format. The editable document remains an n1ce-core model.
//! No UI object or Python interpreter crosses this crate's boundary.

mod export;
mod import;
mod ocr;
mod runtime;
mod table_import;
#[cfg(test)]
mod tests;

pub use export::{export_pdf, export_pdf_bytes};
pub use import::{ImportOptions, OcrMode, import_pdf, import_pdf_bytes};
pub use ocr::discover_ocr_languages;
pub use runtime::{PdfInspection, SourceInfo, inspect_pdf, source_info};
pub use runtime::{
    RenderedPage, extract_pdf_text, render_file_thumbnail, render_source_page, runtime_available,
};

use thiserror::Error;

pub type Result<T> = std::result::Result<T, PdfError>;

#[derive(Debug, Error)]
pub enum PdfError {
    #[error("{0}")]
    Runtime(String),
    #[error("PDF processing failed: {0}")]
    Pdfium(String),
    #[error("PDF export failed: {0}")]
    Export(String),
    #[error("OCR failed: {0}")]
    Ocr(String),
    #[error("Image processing failed: {0}")]
    Image(String),
    #[error("Project data is invalid: {0}")]
    Project(String),
    #[error("{0}")]
    InvalidInput(String),
    #[error(transparent)]
    Io(#[from] std::io::Error),
}

impl From<pdfium_render::prelude::PdfiumError> for PdfError {
    fn from(value: pdfium_render::prelude::PdfiumError) -> Self {
        Self::Pdfium(value.to_string())
    }
}

impl From<image::ImageError> for PdfError {
    fn from(value: image::ImageError) -> Self {
        Self::Image(value.to_string())
    }
}

pub(crate) const PROJECT_ATTACHMENT: &str = "N1cePDF-editable-document.n1pdf";
pub(crate) const PROJECT_MAGIC: &[u8] = b"N1CEPDF-EDITABLE-1\n";

pub(crate) const PROJECT_TABLE_MAGIC: &[u8] = b"N1CEPDF-EDITABLE-2\n";

mod checkboxes;
pub use checkboxes::{PageFields, SourceCheckbox, page_fields};
mod pages;
pub use pages::{PhysicalPageEdit, edit_physical_page};
