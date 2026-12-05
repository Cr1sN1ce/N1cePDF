use crate::{
    PROJECT_ATTACHMENT, PROJECT_MAGIC, PROJECT_TABLE_MAGIC, PdfError, Result, ocr,
    runtime::{visual_fingerprint, with_pdfium},
};
use image::ImageFormat;
use n1ce_core::{
    Document, ImageAsset, ImagePlacement, ImageRef, ImportReport, ImportWarning, Inline,
    PageImportReport, PageSettings, Paragraph, Rect, TextRun, TextStyle,
};
use pdfium_render::prelude::*;
use sha2::{Digest, Sha256};
use std::{
    io::Cursor,
    path::{Path, PathBuf},
    sync::Arc,
};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum OcrMode {
    #[default]
    Auto,
    Always,
    Never,
}

#[derive(Clone, Debug)]
pub struct ImportOptions {
    pub ocr: OcrMode,
    pub languages: Vec<String>,
    pub tesseract: Option<PathBuf>,
    pub tessdata: Option<PathBuf>,
    pub password: Option<String>,
    pub preserve_page_breaks: bool,
}

impl Default for ImportOptions {
    fn default() -> Self {
        Self {
            ocr: OcrMode::Auto,
            languages: vec!["eng".into()],
            tesseract: None,
            tessdata: None,
            password: None,
            preserve_page_breaks: true,
        }
    }
}

pub fn import_pdf(path: &Path, options: &ImportOptions) -> Result<Document> {
    let bytes = std::fs::read(path)?;
    let title = path.file_stem().unwrap_or_default().to_string_lossy();
    import_pdf_bytes(&bytes, &title, options)
}

pub fn import_pdf_bytes(bytes: &[u8], title: &str, options: &ImportOptions) -> Result<Document> {
    with_pdfium(|pdfium| {
        let source = pdfium.load_pdf_from_byte_slice(bytes, options.password.as_deref())?;
        let (saved, state_warning) = restore_embedded(&source)?;
        if let Some(mut document) = saved {
            // The embedded state intentionally excludes the previous original.
            // Source preview now shows this PDF, with its current page count.
            document.source_pdf = Some(Arc::new(bytes.to_vec()));
            document.source_pages = source
                .pages()
                .iter()
                .map(|page| PageSettings {
                    width: page.width().value,
                    height: page.height().value,
                    ..Default::default()
                })
                .collect();
            return Ok(document);
        }
        let mut document = Document::new();
        document.title = title.to_owned();
        document.paragraphs.clear();
        document.source_pdf = Some(Arc::new(bytes.to_vec()));
        document.import_report = ImportReport {
            pages_total: source.pages().len() as usize,
            ..Default::default()
        };
        if let Some(warning) = state_warning {
            document.import_report.warnings.push(warning);
        }
        if source.pages().is_empty() {
            return Err(PdfError::InvalidInput("The PDF contains no pages".into()));
        }

        for (page_index, page) in source.pages().iter().enumerate() {
            let width = page.width().value;
            let height = page.height().value;
            let margin = (width.min(height) * 0.08).clamp(12.0, 51.0);
            let settings = PageSettings {
                width,
                height,
                margin_left: margin,
                margin_right: margin,
                margin_top: margin,
                margin_bottom: margin,
            };
            settings
                .validate()
                .map_err(|e| PdfError::InvalidInput(e.to_string()))?;
            if page_index == 0 {
                document.page = settings.clone();
            }
            document.source_pages.push(settings.clone());
            let mut report = PageImportReport {
                page_index,
                ..Default::default()
            };
            let start = document.paragraphs.len();
            let paths: Vec<_> = page
                .objects()
                .iter()
                .filter(|object| object.as_path_object().is_some())
                .filter_map(|object| object.bounds().ok().map(|b| page_rect(b.to_rect(), height)))
                .collect();
            let mut page_paragraphs =
                extract_native(&page, page_index, &mut document, &mut report, &paths)?;
            let mut figures = Vec::new();
            for object in page.objects().iter() {
                collect_images(
                    &object,
                    PdfMatrix::IDENTITY,
                    0,
                    &source,
                    &page,
                    page_index,
                    &mut document,
                    &mut figures,
                    &mut report,
                )?;
            }

            let native_empty = report.imported_chars == 0;
            let use_ocr =
                options.ocr == OcrMode::Always || (options.ocr == OcrMode::Auto && native_empty);
            if use_ocr {
                let render = page
                    .render_with_config(
                        &PdfRenderConfig::new()
                            .set_target_width((width * 2.5).clamp(512.0, 5000.0) as i32),
                    )?
                    .as_image()?;
                match ocr::recognize(
                    &render,
                    options,
                    Rect {
                        x: 0.0,
                        y: 0.0,
                        width,
                        height,
                    },
                    page_index,
                    &mut document,
                ) {
                    Ok(found) if !found.is_empty() => {
                        report.ocr_chars = found.iter().map(|p| visible_count(&p.text())).sum();
                        report.imported_chars = report.ocr_chars;
                        page_paragraphs = found;
                        // A full-page scan must not retain the old letters underneath newly editable text.
                        // The untouched source remains available in the source preview/project.
                        let original_count = figures.len();
                        figures.retain(|figure| {
                            figure.bounds.width * figure.bounds.height < width * height * 0.7
                        });
                        if figures.len() != original_count {
                            report.warnings.push("Full-page scan converted to editable text; its original appearance remains in Source preview. Check OCR and page layout before export.".into());
                            report.needs_review = true;
                        }
                    }
                    Ok(_) => {
                        report.warnings.push("OCR found no words on this page. Source images remain available and editable.".into());
                        report.needs_review = true;
                    }
                    Err(error) => {
                        report.warnings.push(error.to_string());
                        report.needs_review = true;
                    }
                }
            } else if options.ocr == OcrMode::Auto {
                // Mixed pages need region OCR; finding one native word must not skip their scan regions.
                for figure in &figures {
                    let overlaps_native = page_paragraphs
                        .iter()
                        .filter_map(|p| p.source_bounds.as_ref())
                        .any(|bounds| {
                            intersection_area(*bounds, figure.bounds)
                                > bounds.width * bounds.height * 0.25
                        });
                    if overlaps_native
                        || figure.asset.pixel_width < 80
                        || figure.asset.pixel_height < 30
                    {
                        continue;
                    }
                    let image = image::load_from_memory(&figure.asset.bytes)?;
                    match ocr::recognize(&image, options, figure.bounds, page_index, &mut document)
                    {
                        Ok(found) if !found.is_empty() => {
                            report.ocr_chars += found
                                .iter()
                                .map(|p| visible_count(&p.text()))
                                .sum::<usize>();
                            report.imported_chars += found
                                .iter()
                                .map(|p| visible_count(&p.text()))
                                .sum::<usize>();
                            page_paragraphs.extend(found);
                            report.needs_review = true;
                            report.warnings.push("Text was found inside an image. OCR text is editable; the image remains available. Review it to avoid duplicated visual text in a flowing export.".into());
                        }
                        Ok(_) => {}
                        Err(error) => {
                            // One diagnostic per page, not one dialog per photo.
                            if !report.warnings.iter().any(|s| s == &error.to_string()) {
                                report.warnings.push(error.to_string());
                            }
                        }
                    }
                }
            }

            if page_paragraphs.is_empty() && figures.is_empty() {
                let id = document.alloc_id();
                page_paragraphs.push(Paragraph {
                    id,
                    source_page: Some(page_index),
                    ..Default::default()
                });
                if native_empty {
                    report.needs_review = true;
                    report.warnings.push("No editable text or images were recovered on this page. The original PDF is retained in Source preview.".into());
                }
            }
            attach_figures(
                figures,
                &mut page_paragraphs,
                &mut document,
                page_index,
                width,
                &mut report,
            );
            page_paragraphs.sort_by(|a, b| {
                let a = a.source_bounds.unwrap_or_default();
                let b = b.source_bounds.unwrap_or_default();
                a.y.total_cmp(&b.y).then_with(|| a.x.total_cmp(&b.x))
            });
            crate::table_import::import_tables(&mut document, &mut page_paragraphs, &paths);
            if let Some(first) = page_paragraphs.first_mut() {
                if page_index > 0 && options.preserve_page_breaks {
                    first.style.page_break_before = true;
                }
                if page_index > 0 && document.source_pages[page_index - 1] != settings {
                    first.page_settings = Some(settings);
                }
            }
            document.paragraphs.extend(page_paragraphs);
            if document.paragraphs.len() == start {
                let id = document.alloc_id();
                document.paragraphs.push(Paragraph::new(id, ""));
            }
            for annotation in page.annotations().iter() {
                if annotation.annotation_type() != PdfPageAnnotationType::Link {
                    report.needs_review = true;
                    document.import_report.omitted_regions.push(ImportWarning {
                        page_index, bounds: annotation.bounds().ok().map(|r| page_rect(r, height)),
                        message: format!("{:?} annotation retained in the original PDF; not converted into flowing content", annotation.annotation_type()),
                    });
                }
            }
            document.import_report.pages_processed += 1;
            document.import_report.pages.push(report);
        }
        document.refresh_next_id();
        document
            .validate()
            .map_err(|e| PdfError::Project(e.to_string()))?;
        Ok(document)
    })
}

fn restore_embedded(source: &PdfDocument<'_>) -> Result<(Option<Document>, Option<String>)> {
    for index in source.attachments().as_range() {
        let attachment = source.attachments().get(index)?;
        if attachment.name() != PROJECT_ATTACHMENT {
            continue;
        }
        let data = attachment.save_to_bytes()?;
        let table_attachment = data.starts_with(PROJECT_TABLE_MAGIC);
        let prefix = if table_attachment {
            PROJECT_TABLE_MAGIC.len()
        } else {
            PROJECT_MAGIC.len()
        };
        let model_start = prefix + if table_attachment { 64 } else { 32 };
        if (!table_attachment && !data.starts_with(PROJECT_MAGIC)) || data.len() < model_start {
            return Ok((
                None,
                Some("Embedded editor state is invalid; importing the visible PDF instead.".into()),
            ));
        }
        let expected = &data[prefix..prefix + 32];
        if visual_fingerprint(source)?.as_slice() != expected {
            return Ok((None, Some("This PDF was changed outside N1cePDF. Its embedded editor state no longer matches; the visible PDF was imported instead.".into())));
        }
        return match n1ce_core::decode_project(&data[model_start..]) {
            Ok(document) => {
                let visible = source
                    .pages()
                    .iter()
                    .map(|page| page.text().map(|text| text.all()))
                    .collect::<std::result::Result<Vec<_>, _>>()?
                    .join("\n");
                let actual = normalized_text(&visible);
                let expected = normalized_text(&document.text());
                let consistent = if !table_attachment {
                    document.tables.is_empty() && actual == expected
                } else {
                    let frequencies = |text: &str| {
                        let mut counts = std::collections::BTreeMap::new();
                        for ch in text.chars() {
                            *counts.entry(ch).or_insert(0_u32) += 1;
                        }
                        counts
                    };
                    !document.tables.is_empty()
                        && Sha256::digest(crate::export::normalized(&visible).as_bytes())[..]
                            == data[prefix + 32..model_start]
                        && frequencies(&actual) == frequencies(&expected)
                };
                if !consistent {
                    Ok((None,Some("Embedded editor text does not match the visible PDF; importing PDF content instead.".into())))
                } else {
                    Ok((Some(document), None))
                }
            }
            Err(error) => Ok((
                None,
                Some(format!(
                    "Embedded editor state could not be read ({error}); importing the visible PDF instead."
                )),
            )),
        };
    }
    Ok((None, None))
}

#[derive(Default)]
struct Line {
    runs: Vec<Inline>,
    bounds: Option<Rect>,
    size: f32,
}

impl Line {
    fn push(&mut self, character: char, style: TextStyle, bounds: Option<Rect>) {
        self.size = self.size.max(style.size);
        if let Some(rect) = bounds {
            self.bounds = Some(self.bounds.map(|old| union(old, rect)).unwrap_or(rect));
        }
        match self.runs.last_mut() {
            Some(Inline::Text(last)) if last.style == style => last.text.push(character),
            _ => self.runs.push(Inline::Text(TextRun {
                text: character.to_string(),
                style,
            })),
        }
    }
    fn text(&self) -> String {
        self.runs
            .iter()
            .filter_map(|run| match run {
                Inline::Text(t) => Some(t.text.as_str()),
                _ => None,
            })
            .collect()
    }
}

fn extract_native(
    page: &PdfPage<'_>,
    page_index: usize,
    document: &mut Document,
    report: &mut PageImportReport,
    paths: &[Rect],
) -> Result<Vec<Paragraph>> {
    let text = page.text()?;
    let complete = text.all();
    report.native_chars = visible_count(&complete);
    let height = page.height().value;
    let links: Vec<_> = page
        .links()
        .iter()
        .filter_map(|link| {
            Some((
                link.rect().ok()?,
                link.action()?.as_uri_action()?.uri().ok()?,
            ))
        })
        .collect();
    let vertical: Vec<_> = paths
        .iter()
        .filter(|r| r.width <= 2.2 && r.height >= 9.0)
        .collect();
    let horizontal: Vec<_> = paths
        .iter()
        .filter(|r| r.height <= 2.2 && r.width >= 9.0)
        .collect();
    let mut lines = Vec::<Line>::new();
    let mut line = Line::default();
    let mut missing_unicode = 0;
    let mut page_pixels = None;
    for character in text.chars().iter() {
        let ch = character.unicode_char().unwrap_or('\u{fffd}');
        if ch == '\r' || ch == '\n' {
            if !line.runs.is_empty() {
                lines.push(std::mem::take(&mut line));
            }
            continue;
        }
        if (ch.is_control() && ch != '\t') || noncharacter(ch) || ch == '\u{fffd}' {
            missing_unicode += 1;
            if let Ok(tight) = character.tight_bounds()
                && tight.width().value > 0.0
                && tight.height().value > 0.0
            {
                let size = character.scaled_font_size().value.abs().clamp(0.5, 4096.0);
                let baseline = character
                    .origin_y()
                    .map(|y| height - y.value)
                    .unwrap_or(height - tight.bottom().value);
                let mut bounds = page_rect(tight, height);
                bounds.x = (bounds.x - 0.25).max(0.0);
                bounds.width += 0.5;
                bounds.y = (baseline - size * 0.85).max(0.0);
                bounds.height = size * 1.15;
                if page_pixels.is_none() {
                    page_pixels = Some(
                        page.render_with_config(&PdfRenderConfig::new().set_target_width(
                            (page.width().value * 4.0).clamp(512.0, 5000.0) as i32,
                        ))?
                        .as_image()?,
                    );
                }
                if let Some(reference) = preserve_glyph(
                    page_pixels.as_ref().unwrap(),
                    page.width().value,
                    height,
                    bounds,
                    page_index,
                    document,
                )? {
                    line.size = line.size.max(size);
                    line.bounds = Some(line.bounds.map(|r| union(r, bounds)).unwrap_or(bounds));
                    line.runs.push(Inline::Image(reference));
                    report.preserved_glyphs += 1;
                }
            }
            continue;
        }
        let raw_bounds = character
            .loose_bounds()
            .or_else(|_| character.tight_bounds())
            .ok();
        let bounds = raw_bounds
            .map(|bounds| page_rect(bounds, height))
            .filter(|r| r.width.is_finite() && r.height.is_finite() && r.height > 0.0);
        let family = character.font_name();
        let family = family
            .split_once('+')
            .filter(|(prefix, _)| {
                prefix.len() == 6 && prefix.bytes().all(|ch| ch.is_ascii_uppercase())
            })
            .map(|(_, name)| name)
            .unwrap_or(&family);
        let mut style = TextStyle {
            font_family: if family.trim().is_empty() {
                "DejaVu Sans".into()
            } else {
                family.to_owned()
            },
            size: character.scaled_font_size().value.abs().clamp(0.5, 4096.0),
            bold: matches!(
                character.font_weight(),
                Some(
                    PdfFontWeight::Weight600
                        | PdfFontWeight::Weight700Bold
                        | PdfFontWeight::Weight800
                        | PdfFontWeight::Weight900
                )
            ) || family.to_ascii_lowercase().contains("bold"),
            italic: character.font_is_italic() || family.to_ascii_lowercase().contains("italic"),
            ..Default::default()
        };
        if !style.size.is_finite() {
            style.size = 12.0;
        }
        if let Ok(color) = character.fill_color() {
            style.color = [color.red(), color.green(), color.blue(), color.alpha()];
        }
        if let Some(bounds) = raw_bounds {
            for (rect, uri) in &links {
                let x = PdfPoints::new((bounds.left().value + bounds.right().value) * 0.5);
                let y = PdfPoints::new((bounds.bottom().value + bounds.top().value) * 0.5);
                if rect.contains(x, y) {
                    style.link = Some(uri.clone());
                    break;
                }
            }
        }
        // PDFium synthesizes spaces between separately positioned words.
        // Their font metadata is a placeholder (commonly size 1 with no font),
        // not the surrounding text's typography. Giving them that tiny advance
        // makes complete words appear concatenated even though no characters
        // were lost. Keep the space and inherit an actual neighboring style.
        if ch.is_whitespace() && character.is_generated().unwrap_or(false) {
            style = line
                .runs
                .iter()
                .rev()
                .find_map(|run| match run {
                    Inline::Text(text) => Some(text.style.clone()),
                    Inline::Image(_) => None,
                })
                .unwrap_or_default();
        }
        let generated_space = ch.is_whitespace() && character.is_generated().unwrap_or(false);
        if !ch.is_whitespace()
            && let (Some(old), Some(new)) = (line.bounds, bounds)
        {
            let y = new.y + new.height * 0.5;
            let x = new.x + new.width * 0.5;
            if vertical.iter().any(|rule| {
                let edge = rule.x + rule.width * 0.5;
                rule.y <= y && y <= rule.y + rule.height && old.x < edge && edge <= x
            }) {
                lines.push(std::mem::take(&mut line));
            }
        }
        line.push(ch, style, if generated_space { None } else { bounds });
    }
    if !line.runs.is_empty() {
        lines.push(line);
    }
    let mut paragraphs = Vec::<Paragraph>::new();
    let mut previous_line: Option<(Rect, f32)> = None;
    for line in lines {
        if line.text().trim().is_empty() && !line.runs.iter().any(|r| matches!(r, Inline::Image(_)))
        {
            previous_line = None;
            continue;
        }
        let merge = previous_line
            .zip(line.bounds)
            .is_some_and(|((previous, size), current)| {
                let gap = current.y - (previous.y + previous.height);
                (current.x - previous.x).abs() <= size.max(line.size) * 0.8
                    && !horizontal.iter().any(|r| {
                        let y = r.y + r.height * 0.5;
                        r.x <= current.x
                            && current.x <= r.x + r.width
                            && previous.y + previous.height * 0.5 < y
                            && y <= current.y + current.height * 0.5
                    })
                    && gap >= -size * 0.2
                    && gap <= size.max(line.size) * 0.8
                    && (size - line.size).abs() <= size.max(line.size) * 0.2
            });
        if merge {
            let paragraph = paragraphs
                .last_mut()
                .expect("previous line has a paragraph");
            let style = match paragraph.runs.last() {
                Some(Inline::Text(run)) => run.style.clone(),
                _ => TextStyle::default(),
            };
            paragraph.runs.push(Inline::Text(TextRun {
                text: " ".into(),
                style,
            }));
            paragraph.runs.extend(line.runs);
            paragraph.source_bounds = Some(union(
                paragraph.source_bounds.unwrap_or_default(),
                line.bounds.unwrap_or_default(),
            ));
        } else {
            paragraphs.push(Paragraph {
                id: document.alloc_id(),
                runs: line.runs,
                source_page: Some(page_index),
                source_bounds: line.bounds,
                ..Default::default()
            });
        }
        previous_line = line.bounds.map(|bounds| (bounds, line.size));
    }
    let imported: String = paragraphs.iter().map(Paragraph::text).collect();
    if normalized_text(&complete) != normalized_text(&imported) {
        // Reconstruction must never silently drop characters. Preserve the full extractor output.
        let cleaned = complete.replace("\r\n", "\n").replace('\r', "\n");
        paragraphs = vec![Paragraph {
            id: document.alloc_id(),
            runs: vec![Inline::Text(TextRun {
                text: cleaned,
                style: TextStyle::default(),
            })],
            source_page: Some(page_index),
            ..Default::default()
        }];
        report.needs_review = true;
        report.warnings.push("Character geometry did not cover the full text. Complete page text was retained; formatting needs review.".into());
    }
    if missing_unicode > 0 {
        report.needs_review = true;
        report.warnings.push(format!("{missing_unicode} PDF characters had no usable Unicode mapping; {} were preserved as editable inline glyph images. Check Source preview or replace them with text.",report.preserved_glyphs));
    }
    report.imported_chars = paragraphs.iter().map(|p| visible_count(&p.text())).sum();
    Ok(paragraphs)
}

struct Figure {
    asset_id: String,
    asset: Arc<ImageAsset>,
    bounds: Rect,
}

#[allow(clippy::too_many_arguments)]
fn collect_images(
    object: &PdfPageObject<'_>,
    parent: PdfMatrix,
    depth: usize,
    source: &PdfDocument<'_>,
    page: &PdfPage<'_>,
    page_index: usize,
    document: &mut Document,
    figures: &mut Vec<Figure>,
    report: &mut PageImportReport,
) -> Result<()> {
    if depth > 64 {
        report.needs_review = true;
        report
            .warnings
            .push("Nested PDF objects exceeded the import depth limit; original retained.".into());
        return Ok(());
    }
    if let Some(form) = object.as_x_object_form_object() {
        let transform = parent.multiply(form.matrix()?);
        for child in form.iter() {
            collect_images(
                &child,
                transform,
                depth + 1,
                source,
                page,
                page_index,
                document,
                figures,
                report,
            )?;
        }
    } else if let Some(image) = object.as_image_object() {
        let bounds = object.bounds()?.to_rect().transform(parent);
        let bounds = page_rect(bounds, page.height().value);
        if bounds.width <= 0.0 || bounds.height <= 0.0 {
            return Ok(());
        }
        match image
            .get_processed_image(source)
            .or_else(|_| image.get_raw_image())
        {
            Ok(pixels) => {
                let mut data = Cursor::new(Vec::new());
                pixels.write_to(&mut data, ImageFormat::Png)?;
                let bytes = data.into_inner();
                let key = format!("{:x}", Sha256::digest(&bytes));
                let asset = Arc::new(ImageAsset {
                    name: format!("page-{}-image-{}.png", page_index + 1, figures.len() + 1),
                    mime_type: "image/png".into(),
                    bytes,
                    pixel_width: pixels.width(),
                    pixel_height: pixels.height(),
                });
                document
                    .assets
                    .entry(key.clone())
                    .or_insert_with(|| asset.clone());
                figures.push(Figure {
                    asset_id: key,
                    asset,
                    bounds,
                });
            }
            Err(error) => {
                report.needs_review = true;
                document.import_report.omitted_regions.push(ImportWarning {
                    page_index,
                    bounds: Some(bounds),
                    message: format!("Image could not be decoded ({error}); original retained"),
                });
            }
        }
    } else if object.object_type() != PdfPageObjectType::Text {
        report.needs_review = true;
        document.import_report.omitted_regions.push(ImportWarning {
            page_index,
            bounds: object
                .bounds()
                .ok()
                .map(|quad| page_rect(quad.to_rect().transform(parent), page.height().value)),
            message: format!(
                "{:?} graphic retained in Source preview; not converted to flowing content",
                object.object_type()
            ),
        });
    }
    Ok(())
}

fn attach_figures(
    figures: Vec<Figure>,
    paragraphs: &mut Vec<Paragraph>,
    document: &mut Document,
    page_index: usize,
    page_width: f32,
    report: &mut PageImportReport,
) {
    for figure in figures {
        let overlapping = paragraphs.iter().enumerate().find(|(_, p)| {
            p.source_bounds.is_some_and(|r| {
                r.y < figure.bounds.y + figure.bounds.height && r.y + r.height > figure.bounds.y
            })
        });
        let placement = if figure.bounds.width < page_width * 0.45 && overlapping.is_some() {
            if figure.bounds.x + figure.bounds.width * 0.5 > page_width * 0.5 {
                ImagePlacement::WrapRight
            } else {
                ImagePlacement::WrapLeft
            }
        } else {
            ImagePlacement::Block
        };
        let reference = ImageRef {
            id: document.alloc_id(),
            asset_id: figure.asset_id,
            width: figure.bounds.width,
            height: figure.bounds.height,
            placement,
            alt: figure.asset.name.clone(),
            ..Default::default()
        };
        if matches!(
            placement,
            ImagePlacement::WrapLeft | ImagePlacement::WrapRight
        ) {
            let index = overlapping.map(|(i, _)| i).unwrap();
            paragraphs[index].runs.insert(0, Inline::Image(reference));
        } else {
            paragraphs.push(Paragraph {
                id: document.alloc_id(),
                runs: vec![Inline::Image(reference)],
                source_page: Some(page_index),
                source_bounds: Some(figure.bounds),
                ..Default::default()
            });
        }
        report.image_count += 1;
    }
}

pub(crate) fn visible_count(text: &str) -> usize {
    text.chars()
        .filter(|c| !c.is_whitespace() && *c != '\u{fffc}')
        .count()
}
fn normalized_text(text: &str) -> String {
    text.chars()
        .filter(|c| {
            !c.is_whitespace()
                && *c != '\u{fffc}'
                && *c != '\u{fffd}'
                && !c.is_control()
                && !noncharacter(*c)
        })
        .collect()
}
fn noncharacter(ch: char) -> bool {
    let value = ch as u32;
    (0xfdd0..=0xfdef).contains(&value) || (value & 0xffff) == 0xfffe || (value & 0xffff) == 0xffff
}

fn preserve_glyph(
    pixels: &image::DynamicImage,
    page_width: f32,
    page_height: f32,
    bounds: Rect,
    page_index: usize,
    document: &mut Document,
) -> Result<Option<ImageRef>> {
    let sx = pixels.width() as f32 / page_width;
    let sy = pixels.height() as f32 / page_height;
    let x = (bounds.x * sx).floor().max(0.0) as u32;
    let y = (bounds.y * sy).floor().max(0.0) as u32;
    let right = ((bounds.x + bounds.width) * sx)
        .ceil()
        .min(pixels.width() as f32) as u32;
    let bottom = ((bounds.y + bounds.height) * sy)
        .ceil()
        .min(pixels.height() as f32) as u32;
    if right <= x || bottom <= y {
        return Ok(None);
    }
    let image = pixels.crop_imm(x, y, right - x, bottom - y);
    let mut bytes = Cursor::new(Vec::new());
    image.write_to(&mut bytes, ImageFormat::Png)?;
    let bytes = bytes.into_inner();
    let key = format!("{:x}", Sha256::digest(&bytes));
    document.assets.entry(key.clone()).or_insert_with(|| {
        Arc::new(ImageAsset {
            name: format!("page-{}-unmapped-glyph.png", page_index + 1),
            mime_type: "image/png".into(),
            bytes,
            pixel_width: image.width(),
            pixel_height: image.height(),
        })
    });
    Ok(Some(ImageRef {
        id: document.alloc_id(),
        asset_id: key,
        width: (right - x) as f32 / sx,
        height: (bottom - y) as f32 / sy,
        placement: ImagePlacement::Inline,
        alt: format!(
            "Unmapped glyph preserved from source page {}",
            page_index + 1
        ),
        ..Default::default()
    }))
}
fn page_rect(rect: PdfRect, height: f32) -> Rect {
    Rect {
        x: rect.left().value,
        y: height - rect.top().value,
        width: rect.width().value,
        height: rect.height().value,
    }
}
fn union(a: Rect, b: Rect) -> Rect {
    let x = a.x.min(b.x);
    let y = a.y.min(b.y);
    Rect {
        x,
        y,
        width: (a.x + a.width).max(b.x + b.width) - x,
        height: (a.y + a.height).max(b.y + b.height) - y,
    }
}
fn intersection_area(a: Rect, b: Rect) -> f32 {
    ((a.x + a.width).min(b.x + b.width) - a.x.max(b.x)).max(0.0)
        * ((a.y + a.height).min(b.y + b.height) - a.y.max(b.y)).max(0.0)
}
