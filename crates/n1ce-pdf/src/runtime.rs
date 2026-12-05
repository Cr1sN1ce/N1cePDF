use crate::{PdfError, Result};
use pdfium_render::prelude::*;
use sha2::{Digest, Sha256};
use std::{path::PathBuf, sync::Mutex};

// A single owner serializes library initialization and complete PDF operations.
// Rendering and import may run on workers, but native handles never leave here.
static PDFIUM: Mutex<Option<Pdfium>> = Mutex::new(None);

fn load_pdfium() -> Result<Pdfium> {
    let mut candidates = Vec::<PathBuf>::new();
    if let Some(path) = std::env::var_os("N1CEPDF_PDFIUM") {
        let path = PathBuf::from(path);
        candidates.push(if path.is_dir() {
            Pdfium::pdfium_platform_library_name_at_path(&path)
        } else {
            path
        });
    }
    if let Ok(executable) = std::env::current_exe()
        && let Some(dir) = executable.parent()
    {
        candidates.push(Pdfium::pdfium_platform_library_name_at_path(dir));
        candidates.push(Pdfium::pdfium_platform_library_name_at_path(
            &dir.join("runtime"),
        ));
        candidates.push(Pdfium::pdfium_platform_library_name_at_path(
            &dir.join("runtime/pdfium"),
        ));
        candidates.push(Pdfium::pdfium_platform_library_name_at_path(
            &dir.join("runtime/pdfium/lib"),
        ));
    }
    candidates.push(Pdfium::pdfium_platform_library_name_at_path(
        &PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../runtime/pdfium"),
    ));
    candidates.push(Pdfium::pdfium_platform_library_name_at_path(
        &PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../runtime/pdfium/lib"),
    ));
    let mut errors = Vec::new();
    for candidate in candidates {
        if !candidate.is_file() {
            continue;
        }
        match Pdfium::bind_to_library(&candidate) {
            Ok(bindings) => return Ok(Pdfium::new(bindings)),
            Err(PdfiumError::PdfiumLibraryBindingsAlreadyInitialized) => {
                return Ok(Pdfium::default());
            }
            Err(error) => errors.push(format!("{}: {error}", candidate.display())),
        }
    }
    match Pdfium::bind_to_system_library() {
        Ok(bindings) => return Ok(Pdfium::new(bindings)),
        Err(PdfiumError::PdfiumLibraryBindingsAlreadyInitialized) => return Ok(Pdfium::default()),
        Err(error) => errors.push(error.to_string()),
    }
    Err(PdfError::Runtime(format!(
        "PDFium runtime is unavailable. Install the N1cePDF runtime package or set N1CEPDF_PDFIUM to {}. {}",
        Pdfium::pdfium_platform_library_name().to_string_lossy(),
        errors.join("; ")
    )))
}

pub(crate) fn with_pdfium<T>(action: impl FnOnce(&Pdfium) -> Result<T>) -> Result<T> {
    let mut guard = PDFIUM
        .lock()
        .map_err(|_| PdfError::Runtime("PDF runtime lock was interrupted".into()))?;
    if guard.is_none() {
        *guard = Some(load_pdfium()?);
    }
    action(guard.as_ref().expect("initialized above"))
}

pub fn runtime_available() -> Result<()> {
    with_pdfium(|_| Ok(()))
}

pub fn extract_pdf_text(bytes: &[u8]) -> Result<String> {
    with_pdfium(|pdfium| {
        let document = pdfium.load_pdf_from_byte_slice(bytes, None)?;
        let pages = document
            .pages()
            .iter()
            .map(|page| page.text().map(|text| text.all()))
            .collect::<std::result::Result<Vec<_>, _>>()?;
        Ok(pages.join("\n"))
    })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PdfInspection {
    pub pages: usize,
    pub image_occurrences: usize,
    pub links: usize,
}

/// Counts actual PDF objects without reading the embedded editable state.
pub fn inspect_pdf(bytes: &[u8]) -> Result<PdfInspection> {
    fn images(object: &PdfPageObject<'_>, depth: usize) -> usize {
        if depth > 64 {
            return 0;
        }
        if object.as_image_object().is_some() {
            return 1;
        }
        object.as_x_object_form_object().map_or(0, |form| {
            form.iter().map(|child| images(&child, depth + 1)).sum()
        })
    }
    with_pdfium(|pdfium| {
        let document = pdfium.load_pdf_from_byte_slice(bytes, None)?;
        let mut result = PdfInspection {
            pages: document.pages().len() as usize,
            image_occurrences: 0,
            links: 0,
        };
        for page in document.pages().iter() {
            result.image_occurrences += page
                .objects()
                .iter()
                .map(|object| images(&object, 0))
                .sum::<usize>();
            result.links += page.links().iter().count();
        }
        Ok(result)
    })
}

#[derive(Clone, Debug)]
pub struct RenderedPage {
    pub width: u32,
    pub height: u32,
    pub rgba: Vec<u8>,
}

#[derive(Default, Debug)]
pub struct SourceInfo {
    pub properties: Vec<(String, String)>,
    pub bookmarks: Vec<(usize, String, Option<usize>)>,
}

pub fn source_info(bytes: &[u8]) -> Result<SourceInfo> {
    with_pdfium(|pdfium| {
        let doc = pdfium.load_pdf_from_byte_slice(bytes, None)?;
        let mut info = SourceInfo::default();
        for field in doc.metadata().iter() {
            info.properties
                .push((format!("{:?}", field.tag_type()), field.value().to_owned()));
        }
        if let Ok(revision) = doc.permissions().security_handler_revision() {
            info.properties
                .push(("Security".into(), format!("{revision:?}")));
        }
        let mut depths = std::collections::HashMap::new();
        for bookmark in doc.bookmarks().iter() {
            let depth = bookmark
                .parent()
                .and_then(|p| depths.get(&p).copied())
                .map_or(0, |n: usize| n + 1);
            let page = bookmark
                .destination()
                .and_then(|d| d.page_index().ok())
                .or_else(|| {
                    bookmark.action().and_then(|a| {
                        a.as_local_destination_action()?
                            .destination()
                            .ok()?
                            .page_index()
                            .ok()
                    })
                })
                .and_then(|n| usize::try_from(n).ok());
            info.bookmarks
                .push((depth, bookmark.title().unwrap_or_default(), page));
            depths.insert(bookmark, depth);
        }
        Ok(info)
    })
}

pub fn render_file_thumbnail(path: &std::path::Path) -> Result<RenderedPage> {
    with_pdfium(|pdfium| {
        let doc = pdfium.load_pdf_from_file(path, None)?;
        let page = doc.pages().get(0)?;
        let bitmap = page.render_with_config(
            &PdfRenderConfig::new()
                .set_target_width(150)
                .set_maximum_height(190),
        )?;
        Ok(RenderedPage {
            width: bitmap.width() as u32,
            height: bitmap.height() as u32,
            rgba: bitmap.as_rgba_bytes(),
        })
    })
}

pub fn render_source_page(bytes: &[u8], page_index: usize, width: u32) -> Result<RenderedPage> {
    if !(16..=8192).contains(&width) {
        return Err(PdfError::InvalidInput(
            "Preview width must be between 16 and 8192 pixels".into(),
        ));
    }
    with_pdfium(|pdfium| {
        let document = pdfium.load_pdf_from_byte_slice(bytes, None)?;
        let index = i32::try_from(page_index)
            .map_err(|_| PdfError::InvalidInput("Page index is too large".into()))?;
        let page = document.pages().get(index)?;
        let bitmap =
            page.render_with_config(&PdfRenderConfig::new().set_target_width(width as i32))?;
        Ok(RenderedPage {
            width: bitmap.width() as u32,
            height: bitmap.height() as u32,
            rgba: bitmap.as_rgba_bytes(),
        })
    })
}

/// Binds embedded editor state to what the current PDF actually displays and says.
/// Metadata/serialization changes do not invalidate state; changed pages do.
pub(crate) fn visual_fingerprint(document: &PdfDocument<'_>) -> Result<[u8; 32]> {
    let mut hash = Sha256::new();
    hash.update(b"N1cePDF visible-content fingerprint v1");
    hash.update(document.pages().len().to_le_bytes());
    for page in document.pages().iter() {
        hash.update(page.width().value.to_le_bytes());
        hash.update(page.height().value.to_le_bytes());
        hash.update(page.text()?.all().as_bytes());
        let bitmap = page.render_with_config(&PdfRenderConfig::new().set_target_width(512))?;
        hash.update(bitmap.width().to_le_bytes());
        hash.update(bitmap.height().to_le_bytes());
        hash.update(bitmap.as_rgba_bytes());
        for link in page.links().iter() {
            if let Ok(rect) = link.rect() {
                for value in [
                    rect.left().value,
                    rect.bottom().value,
                    rect.right().value,
                    rect.top().value,
                ] {
                    hash.update(value.to_le_bytes());
                }
            }
            if let Some(action) = link.action()
                && let Some(uri) = action.as_uri_action()
            {
                hash.update(uri.uri()?.as_bytes());
            }
        }
    }
    Ok(hash.finalize().into())
}
