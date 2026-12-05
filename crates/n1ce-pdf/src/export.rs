use crate::{
    PROJECT_ATTACHMENT, PROJECT_MAGIC, PROJECT_TABLE_MAGIC, PdfError, Result,
    runtime::{visual_fingerprint, with_pdfium},
};
use krilla::{
    Document as PdfOutput,
    action::{Action, LinkAction},
    annotation::{LinkAnnotation, Target},
    color::rgb,
    geom::{PathBuilder, Point, Rect, Size, Transform},
    image::Image as PdfImage,
    metadata::Metadata,
    num::NormalizedF32,
    paint::{Fill, Stroke},
    surface::Surface,
    text::{Font, TextDirection},
};
use n1ce_core::{Document, ImagePlacement, ImportReport, Inline, PageImportReport};
use n1ce_layout::{LayoutPlan, PlacedImage, font_data};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet},
    io::Write,
    path::Path,
    sync::Arc,
};

pub fn export_pdf(path: &Path, document: &Document, layout: &LayoutPlan) -> Result<()> {
    let bytes = export_pdf_bytes(document, layout)?;
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut temporary = tempfile::NamedTempFile::new_in(parent)?;
    temporary.write_all(&bytes)?;
    temporary.flush()?;
    temporary.as_file().sync_all()?;
    temporary
        .persist(path)
        .map_err(|error| PdfError::Io(error.error))?;
    Ok(())
}

pub fn export_pdf_bytes(document: &Document, layout: &LayoutPlan) -> Result<Vec<u8>> {
    document
        .validate()
        .map_err(|e| PdfError::Project(e.to_string()))?;
    if layout.pages.is_empty() {
        return Err(PdfError::Export("There are no laid out pages".into()));
    }
    let mut page_text = vec![Vec::new(); layout.pages.len()];
    let mut page_images = vec![Vec::new(); layout.pages.len()];
    let mut page_cells = vec![Vec::new(); layout.pages.len()];
    for cell in &layout.table_cells {
        page_cells
            .get_mut(cell.page)
            .ok_or_else(|| {
                PdfError::Export("A table cell is assigned to a nonexistent page".into())
            })?
            .push(cell);
    }
    if layout
        .pages
        .iter()
        .enumerate()
        .any(|(index, page)| page.index != index)
    {
        return Err(PdfError::Export(
            "Layout page indexes must be in document order".into(),
        ));
    }
    for run in &layout.text {
        page_text
            .get_mut(run.page)
            .ok_or_else(|| {
                PdfError::Export("Text is assigned to a nonexistent layout page".into())
            })?
            .push(run);
    }
    for image in &layout.images {
        page_images
            .get_mut(image.page)
            .ok_or_else(|| {
                PdfError::Export("An image is assigned to a nonexistent layout page".into())
            })?
            .push(image);
    }
    let expected = normalized(&document.text());
    let arranged = normalized(
        &layout
            .text
            .iter()
            .map(|run| run.text.as_str())
            .collect::<String>(),
    );
    if expected != arranged {
        return Err(PdfError::Export("Layout does not cover the complete current document; the existing file was not changed".into()));
    }
    let expected_images: BTreeSet<_> = document
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .filter_map(|r| match r {
            Inline::Image(image) => Some(image.id),
            _ => None,
        })
        .collect();
    let arranged_images: BTreeSet<_> = layout.images.iter().map(|image| image.image_id).collect();
    if expected_images != arranged_images || arranged_images.len() != layout.images.len() {
        return Err(PdfError::Export("Layout does not cover every document image exactly once; the existing file was not changed".into()));
    }
    let mut pdf = PdfOutput::new();
    pdf.set_metadata(Metadata::new().title(document.title.clone()));
    let mut fonts = BTreeMap::<String, Font>::new();
    let mut images = BTreeMap::<String, PdfImage>::new();
    for placed in &layout.images {
        if images.contains_key(&placed.asset_id) {
            continue;
        }
        let asset = document
            .assets
            .get(&placed.asset_id)
            .ok_or_else(|| PdfError::Export("An image resource is missing".into()))?;
        let decoded = image::load_from_memory(&asset.bytes)?.into_rgba8();
        let (width, height) = decoded.dimensions();
        images.insert(
            placed.asset_id.clone(),
            PdfImage::from_rgba8(decoded.into_raw(), width, height),
        );
    }
    for planned_page in &layout.pages {
        let settings = krilla::page::PageSettings::from_wh(
            planned_page.settings.width,
            planned_page.settings.height,
        )
        .ok_or_else(|| PdfError::Export("Invalid page dimensions".into()))?;
        let mut page = pdf.start_page_with(settings);
        let mut annotations = Vec::new();
        {
            let mut surface = page.surface();
            surface.set_fill(None);
            surface.set_stroke(Some(Stroke {
                paint: rgb::Color::new(115, 115, 115).into(),
                width: 0.65,
                ..Default::default()
            }));
            for cell in &page_cells[planned_page.index] {
                let r = cell.rect.translate(-planned_page.rect.min.to_vec2());
                let mut path = PathBuilder::new();
                path.move_to(r.left(), r.top());
                path.line_to(r.right(), r.top());
                path.line_to(r.right(), r.bottom());
                path.line_to(r.left(), r.bottom());
                path.close();
                if let Some(path) = path.finish() {
                    surface.draw_path(&path);
                }
            }
            surface.set_stroke(None);
            for placed in page_images[planned_page.index]
                .iter()
                .copied()
                .filter(|p| p.placement != ImagePlacement::InFront)
            {
                draw_image(
                    &mut surface,
                    placed,
                    planned_page.rect.min.x,
                    planned_page.rect.min.y,
                    &images,
                )?;
            }
            for run in &page_text[planned_page.index] {
                if run.text.is_empty() {
                    continue;
                }
                if !fonts.contains_key(&run.font_key) {
                    let bytes = font_data(&run.font_key).ok_or_else(|| {
                        PdfError::Export(format!("Layout font '{}' is unavailable", run.font_key))
                    })?;
                    let font = Font::new(Arc::new(bytes.to_vec()).into(), 0).ok_or_else(|| {
                        PdfError::Export(format!(
                            "Layout font '{}' could not be embedded",
                            run.font_key
                        ))
                    })?;
                    fonts.insert(run.font_key.clone(), font);
                }
                let font = fonts[&run.font_key].clone();
                let color =
                    rgb::Color::new(run.style.color[0], run.style.color[1], run.style.color[2]);
                surface.set_stroke(None);
                surface.set_fill(Some(Fill {
                    paint: color.into(),
                    opacity: NormalizedF32::new(run.style.color[3] as f32 / 255.0)
                        .unwrap_or(NormalizedF32::ONE),
                    ..Default::default()
                }));
                surface.draw_text(
                    Point::from_xy(run.x, run.baseline),
                    font,
                    run.style.size,
                    &run.text,
                    false,
                    TextDirection::Auto,
                );
                if run.style.underline || run.style.strike {
                    surface.set_fill(None);
                    surface.set_stroke(Some(Stroke {
                        paint: color.into(),
                        width: (run.style.size * 0.06).max(0.5),
                        ..Default::default()
                    }));
                    for (enabled, y) in [
                        (run.style.underline, run.baseline + run.style.size * 0.1),
                        (run.style.strike, run.baseline - run.style.size * 0.3),
                    ] {
                        if enabled {
                            let mut path = PathBuilder::new();
                            path.move_to(run.x, y);
                            path.line_to(run.x + run.width, y);
                            if let Some(path) = path.finish() {
                                surface.draw_path(&path);
                            }
                        }
                    }
                }
                if let Some(uri) = &run.style.link
                    && let Some(rect) = Rect::from_xywh(
                        run.x,
                        run.baseline - run.style.size,
                        run.width.max(1.0),
                        run.style.size * 1.25,
                    )
                {
                    annotations.push(LinkAnnotation::new(
                        rect,
                        Target::Action(Action::Link(LinkAction::new(uri.clone()))),
                    ));
                }
            }
            for placed in page_images[planned_page.index]
                .iter()
                .copied()
                .filter(|p| p.placement == ImagePlacement::InFront)
            {
                draw_image(
                    &mut surface,
                    placed,
                    planned_page.rect.min.x,
                    planned_page.rect.min.y,
                    &images,
                )?;
            }
            surface.finish();
        }
        for annotation in annotations {
            page.add_annotation(annotation.into());
        }
        page.finish();
    }
    let visible = pdf
        .finish()
        .map_err(|error| PdfError::Export(error.to_string()))?;
    let state = n1ce_core::encode_project(&current_export_state(document, layout))
        .map_err(|e| PdfError::Project(e.to_string()))?;
    with_pdfium(|pdfium| {
        let mut output = pdfium.load_pdf_from_byte_slice(&visible, None)?;
        let exported_text: String = output
            .pages()
            .iter()
            .map(|p| p.text().map(|t| t.all()))
            .collect::<std::result::Result<Vec<_>, _>>()?
            .join("\n");
        let actual = normalized(&exported_text);
        let physical = if document.tables.is_empty() {
            expected.clone()
        } else {
            normalized(
                &page_text
                    .iter()
                    .flatten()
                    .map(|run| run.text.as_str())
                    .collect::<String>(),
            )
        };
        let expected = physical;
        if actual != expected {
            let at = expected
                .chars()
                .zip(actual.chars())
                .position(|(a, b)| a != b)
                .unwrap_or(expected.chars().count().min(actual.chars().count()));
            return Err(PdfError::Export(format!(
                "Searchable text did not survive PDF export completely (expected {} characters, found {}; first difference at {}, expected {:?}, found {:?}); the existing file was not changed",
                expected.chars().count(),
                actual.chars().count(),
                at,
                expected
                    .chars()
                    .nth(at)
                    .map(|c| format!("U+{:04X}", c as u32)),
                actual
                    .chars()
                    .nth(at)
                    .map(|c| format!("U+{:04X}", c as u32))
            )));
        }
        let fingerprint = visual_fingerprint(&output)?;
        let mut attachment = Vec::with_capacity(PROJECT_MAGIC.len() + 64 + state.len());
        let table = !document.tables.is_empty();
        attachment.extend_from_slice(if table {
            PROJECT_TABLE_MAGIC
        } else {
            PROJECT_MAGIC
        });
        attachment.extend_from_slice(&fingerprint);
        if table {
            attachment.extend_from_slice(&Sha256::digest(actual.as_bytes()));
        }
        attachment.extend_from_slice(&state);
        output
            .attachments_mut()
            .create_attachment_from_bytes(PROJECT_ATTACHMENT, &attachment)?;
        let bytes = output.save_to_bytes()?;
        let check = pdfium.load_pdf_from_byte_slice(&bytes, None)?;
        if visual_fingerprint(&check)? != fingerprint {
            return Err(PdfError::Export(
                "PDF validation found a visible change while attaching editable state".into(),
            ));
        }
        drop(check);
        Ok(bytes)
    })
}

fn draw_image(
    surface: &mut Surface<'_>,
    placed: &PlacedImage,
    page_x: f32,
    page_y: f32,
    images: &BTreeMap<String, PdfImage>,
) -> Result<()> {
    let image = images
        .get(&placed.asset_id)
        .ok_or_else(|| PdfError::Export("An image resource is missing".into()))?;
    let width = placed.rect.width();
    let height = placed.rect.height();
    let size = Size::from_wh(width, height)
        .ok_or_else(|| PdfError::Export("Invalid image dimensions".into()))?;
    surface.push_transform(&Transform::from_translate(
        placed.rect.min.x - page_x + width * 0.5,
        placed.rect.min.y - page_y + height * 0.5,
    ));
    surface.push_transform(&Transform::from_rotate(placed.rotation));
    surface.push_transform(&Transform::from_translate(-width * 0.5, -height * 0.5));
    surface.draw_image(image.clone(), size);
    surface.pop();
    surface.pop();
    surface.pop();
    Ok(())
}

pub(crate) fn normalized(value: &str) -> String {
    value
        .chars()
        .filter(|c| !c.is_whitespace() && !c.is_control() && *c != '\u{fffc}')
        .collect()
}

/// A shared PDF contains only the current editable content. Source PDFs and
/// assets that were deleted from the model belong in the private project, never
/// as hidden data in an exported PDF.
fn current_export_state(document: &Document, layout: &LayoutPlan) -> Document {
    let mut current = document.clone();
    current.source_pdf = None;
    let used: BTreeSet<_> = current
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .filter_map(|run| match run {
            Inline::Image(image) => Some(image.asset_id.clone()),
            _ => None,
        })
        .collect();
    current.assets.retain(|id, _| used.contains(id));
    current.source_pages = layout
        .pages
        .iter()
        .map(|page| page.settings.clone())
        .collect();
    for paragraph in &mut current.paragraphs {
        paragraph.source_page = None;
        paragraph.source_bounds = None;
    }
    current.import_report = ImportReport {
        pages_total: layout.pages.len(),
        pages_processed: layout.pages.len(),
        ..Default::default()
    };
    if !document.import_report.omitted_regions.is_empty() {
        current.import_report.warnings.push(format!("The source import contained {} graphics or annotations that were not converted into flowing content. They are not included in this exported PDF. Use the original PDF or a project saved before export to review them.",document.import_report.omitted_regions.len()));
    }
    let preserved_glyphs: usize = document
        .import_report
        .pages
        .iter()
        .map(|page| page.preserved_glyphs)
        .sum();
    if preserved_glyphs > 0 {
        current.import_report.warnings.push(format!("{preserved_glyphs} source glyphs did not have Unicode mappings and remain inline images; they are visually preserved but not searchable text."));
    }
    for page in &layout.pages {
        let characters = layout
            .text
            .iter()
            .filter(|run| run.page == page.index)
            .map(|run| normalized(&run.text).chars().count())
            .sum();
        current.import_report.pages.push(PageImportReport {
            page_index: page.index,
            native_chars: characters,
            imported_chars: characters,
            image_count: layout
                .images
                .iter()
                .filter(|image| image.page == page.index)
                .count(),
            ..Default::default()
        });
    }
    current
}
