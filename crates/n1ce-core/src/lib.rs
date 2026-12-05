//! N1cePDF's canonical document. UI and PDF engines adapt to this model; they do
//! not keep independent editable copies of the document.

mod editing;
mod model;
mod project;
mod settings;
mod tables;

pub use editing::*;
pub use model::*;
pub use project::*;
pub use settings::*;
pub use tables::*;

#[derive(Debug, thiserror::Error)]
pub enum CoreError {
    #[error("Invalid document: {0}")]
    InvalidDocument(String),
    #[error("Invalid text position: {0}")]
    InvalidPosition(String),
    #[error("Paragraph {0} does not exist")]
    MissingParagraph(u64),
    #[error("Image {0} does not exist")]
    MissingImage(u64),
    #[error("Image asset {0} does not exist")]
    MissingAsset(String),
    #[error("Unsupported project schema version {0}")]
    UnsupportedVersion(u32),
    #[error("Invalid project archive: {0}")]
    Archive(String),
    #[error(transparent)]
    Io(#[from] std::io::Error),
    #[error(transparent)]
    Json(#[from] serde_json::Error),
    #[error(transparent)]
    Zip(#[from] zip::result::ZipError),
}

pub type Result<T> = std::result::Result<T, CoreError>;
