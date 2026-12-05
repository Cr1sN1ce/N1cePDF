//! Acceptance scenario on read-only user PDFs. Generated outputs belong outside git.
//! Usage: cargo run -p n1ce-pdf --example exercise_document -- --output DIR PDF...
//! Only aggregate results are printed; user text is never printed.
use n1ce_core::{
    Command, Document, Editor, ImageAsset, ImagePatch, ImagePlacement, ImageRef, Inline, Position,
    Selection, StylePatch, save_project,
};
use n1ce_pdf::{
    ImportOptions, OcrMode, export_pdf, extract_pdf_text, import_pdf, import_pdf_bytes, inspect_pdf,
};
use std::{
    collections::BTreeSet,
    error::Error,
    ffi::OsString,
    io::Cursor,
    path::{Path, PathBuf},
    sync::Arc,
    time::Instant,
};

type CheckResult<T> = Result<T, Box<dyn Error>>;

fn ensure(ok: bool, message: &str) -> CheckResult<()> {
    if ok {
        Ok(())
    } else {
        Err(std::io::Error::other(message).into())
    }
}

fn normalize(text: &str) -> String {
    text.chars()
        .filter(|c| !c.is_whitespace() && !c.is_control() && *c != '\u{fffc}')
        .collect()
}

fn same_editable(a: &Document, b: &Document) -> bool {
    a.title == b.title
        && a.page == b.page
        && a.paragraphs.len() == b.paragraphs.len()
        && a.paragraphs.iter().zip(&b.paragraphs).all(|(a, b)| {
            a.id == b.id
                && a.runs == b.runs
                && a.style == b.style
                && a.page_settings == b.page_settings
        })
        && a.assets
            .iter()
            .all(|(id, asset)| b.assets.get(id) == Some(asset))
}

fn image_count(document: &Document) -> usize {
    document
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .filter(|r| matches!(r, Inline::Image(_)))
        .count()
}

fn plan(ctx: &egui::Context, document: &Document) -> n1ce_layout::LayoutPlan {
    let mut result = None;
    let mut output = ctx.run_ui(egui::RawInput::default(), |ui| {
        result = Some(n1ce_layout::layout_document(ui.ctx(), document))
    });
    output.textures_delta.clear();
    result.unwrap()
}

fn check_placement(
    plan: &n1ce_layout::LayoutPlan,
    id: u64,
    placement: ImagePlacement,
) -> CheckResult<()> {
    let matches: Vec<_> = plan
        .images
        .iter()
        .filter(|image| image.image_id == id)
        .collect();
    ensure(
        matches.len() == 1,
        "Inserted image must occur exactly once in the layout",
    )?;
    let image = matches[0];
    ensure(
        image.placement == placement,
        "Image formatting did not reach layout",
    )?;
    let page = &plan.pages[image.page];
    ensure(
        image.rect.left() >= page.rect.left() && image.rect.right() <= page.rect.right() + 0.1,
        "Image falls outside page width",
    )?;
    ensure(
        image.rect.top() >= page.rect.top() && image.rect.bottom() <= page.rect.bottom() + 0.1,
        "Image falls outside page height",
    )?;
    if matches!(
        placement,
        ImagePlacement::WrapLeft | ImagePlacement::WrapRight
    ) {
        for text in plan.text.iter().filter(|text| text.page == image.page) {
            let baseline = text.baseline + page.rect.top();
            if baseline > image.rect.top() + 0.5 && baseline < image.rect.bottom() - 0.5 {
                let left = text.x + page.rect.left();
                let right = left + text.width;
                ensure(
                    right <= image.rect.left() + 0.5 || left >= image.rect.right() - 0.5,
                    "Text enters the image exclusion area",
                )?;
            }
        }
    }
    Ok(())
}

fn export_and_reopen(
    ctx: &egui::Context,
    document: &Document,
    path: &Path,
    image_id: u64,
) -> CheckResult<(Document, usize, f64, f64)> {
    let started = Instant::now();
    let layout = plan(ctx, document);
    let layout_ms = started.elapsed().as_secs_f64() * 1000.0;
    let placement = document
        .image(image_id)
        .ok_or("Inserted image disappeared from the model")?
        .placement;
    check_placement(&layout, image_id, placement)?;
    let started = Instant::now();
    export_pdf(path, document, &layout)?;
    let export_ms = started.elapsed().as_secs_f64() * 1000.0;
    let bytes = std::fs::read(path)?;
    ensure(
        normalize(&extract_pdf_text(&bytes)?) == normalize(&document.text()),
        "Independent PDF extraction lost or reordered text",
    )?;
    let inventory = inspect_pdf(&bytes)?;
    ensure(
        inventory.image_occurrences == image_count(document),
        "Actual PDF image count does not match the model",
    )?;
    let reopened = import_pdf_bytes(
        &bytes,
        "acceptance",
        &ImportOptions {
            ocr: OcrMode::Never,
            ..Default::default()
        },
    )?;
    ensure(
        same_editable(&reopened, document),
        "Editable content changed after PDF reopen",
    )?;
    ensure(
        reopened.image(image_id).is_some(),
        "Reopened image lost its stable ID",
    )?;
    Ok((reopened, inventory.pages, layout_ms, export_ms))
}

fn exercise(input: &Path, output: &Path, number: usize) -> CheckResult<String> {
    let started = Instant::now();
    let imported = import_pdf(
        input,
        &ImportOptions {
            ocr: OcrMode::Never,
            ..Default::default()
        },
    )?;
    let import_ms = started.elapsed().as_secs_f64() * 1000.0;
    let pages = imported.import_report.pages_processed;
    ensure(
        pages == imported.import_report.pages_total,
        "Source pages were omitted",
    )?;
    for report in &imported.import_report.pages {
        ensure(
            report.native_chars == report.imported_chars + report.preserved_glyphs,
            "Native character positions were not accounted for",
        )?;
    }
    let readable: usize = imported
        .import_report
        .pages
        .iter()
        .map(|p| p.imported_chars)
        .sum();
    let preserved: usize = imported
        .import_report
        .pages
        .iter()
        .map(|p| p.preserved_glyphs)
        .sum();
    let mut editor = Editor::new(imported)?;
    let body = editor
        .document
        .paragraphs
        .iter()
        .position(|p| p.char_len() > 100)
        .ok_or("Document needs a body paragraph for this scenario")?;
    let first = editor.document.paragraphs[body].id;
    let next = editor
        .document
        .paragraphs
        .iter()
        .skip(body + 1)
        .find(|p| p.char_len() > 12)
        .ok_or("Document needs a second body paragraph")?
        .id;
    let caret = Position {
        paragraph: first,
        offset: 12,
    };
    let mut pixels = image::RgbaImage::new(160, 120);
    for (x, y, pixel) in pixels.enumerate_pixels_mut() {
        *pixel = image::Rgba([(x * 255 / 160) as u8, (y * 255 / 120) as u8, 160, 255]);
    }
    let mut png = Cursor::new(Vec::new());
    image::DynamicImage::ImageRgba8(pixels).write_to(&mut png, image::ImageFormat::Png)?;
    let asset = Arc::new(ImageAsset {
        name: "acceptance-photo.png".into(),
        mime_type: "image/png".into(),
        bytes: png.into_inner(),
        pixel_width: 160,
        pixel_height: 120,
    });
    editor.transact("Add acceptance image asset", |document| {
        document.assets.insert("acceptance-photo".into(), asset);
        Ok(())
    })?;
    let before_ids: BTreeSet<_> = editor
        .document
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .filter_map(|r| match r {
            Inline::Image(i) => Some(i.id),
            _ => None,
        })
        .collect();
    editor.set_selection(Selection::caret(caret))?;
    editor.execute(Command::InsertImage {
        at: caret,
        image: ImageRef {
            asset_id: "acceptance-photo".into(),
            width: 120.0,
            height: 90.0,
            placement: ImagePlacement::Inline,
            alt: "Generated image for acceptance testing".into(),
            ..Default::default()
        },
    })?;
    let image_id = editor
        .document
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .find_map(|r| match r {
            Inline::Image(i) if !before_ids.contains(&i.id) => Some(i.id),
            _ => None,
        })
        .ok_or("Image insertion failed")?;
    let ctx = egui::Context::default();
    n1ce_layout::install_fonts(&ctx);
    check_placement(
        &plan(&ctx, &editor.document),
        image_id,
        ImagePlacement::Inline,
    )?;
    for placement in [ImagePlacement::WrapLeft, ImagePlacement::WrapRight] {
        editor.execute(Command::UpdateImage {
            id: image_id,
            patch: ImagePatch {
                placement: Some(placement),
                ..Default::default()
            },
        })?;
        check_placement(&plan(&ctx, &editor.document), image_id, placement)?;
    }
    let prefix = "N1cePDF Rust — editare și проверка. ";
    let before = editor
        .document
        .image_position(image_id)
        .ok_or("Image anchor missing")?;
    let start = Position {
        paragraph: first,
        offset: 0,
    };
    editor.set_selection(Selection::caret(start))?;
    editor.execute(Command::ReplaceInline {
        range: Selection::caret(start),
        text: prefix.into(),
    })?;
    let after = editor
        .document
        .image_position(image_id)
        .ok_or("Image anchor disappeared after typing")?;
    ensure(
        after.paragraph == before.paragraph
            && after.offset == before.offset + prefix.chars().count(),
        "Image did not follow insertion before its anchor",
    )?;
    let before_move = editor.document.clone();
    editor.execute(Command::MoveImage {
        id: image_id,
        to: Position {
            paragraph: next,
            offset: 6,
        },
    })?;
    ensure(
        editor.document.image_position(image_id)
            == Some(Position {
                paragraph: next,
                offset: 6,
            }),
        "Image did not move to the target text position",
    )?;
    let before_format = editor.document.clone();
    editor.execute(Command::Format {
        range: Selection {
            anchor: start,
            focus: Position {
                paragraph: next,
                offset: 12,
            },
        },
        patch: StylePatch {
            bold: Some(true),
            italic: Some(true),
            ..Default::default()
        },
    })?;
    let final_edit = editor.document.clone();
    ensure(
        editor.document.style_at(start).bold && editor.document.style_at(start).italic,
        "Range formatting did not reach the first paragraph",
    )?;
    ensure(
        editor
            .document
            .style_at(Position {
                paragraph: next,
                offset: 3,
            })
            .bold
            && editor
                .document
                .style_at(Position {
                    paragraph: next,
                    offset: 3,
                })
                .italic,
        "Range formatting did not cross the paragraph boundary",
    )?;
    ensure(
        editor.undo() && editor.document == before_format,
        "Undo did not restore range formatting",
    )?;
    ensure(
        editor.undo() && editor.document == before_move,
        "Undo did not restore image placement",
    )?;
    ensure(
        editor.redo() && editor.redo() && editor.document == final_edit,
        "Redo did not restore image movement and formatting",
    )?;
    let first_pdf = output.join(format!("document-{number}-first-cycle.pdf"));
    let (reopened, first_pages, layout1, export1) =
        export_and_reopen(&ctx, &editor.document, &first_pdf, image_id)?;
    let mut editor = Editor::new(reopened)?;
    let before = editor
        .document
        .image_position(image_id)
        .ok_or("Reopened image anchor missing")?;
    let at = Position {
        paragraph: before.paragraph,
        offset: 0,
    };
    editor.set_selection(Selection::caret(at))?;
    let second_prefix = "Continued after reopening. ";
    editor.execute(Command::ReplaceInline {
        range: Selection::caret(at),
        text: second_prefix.into(),
    })?;
    ensure(
        editor
            .document
            .image_position(image_id)
            .is_some_and(|p| p.offset == before.offset + second_prefix.chars().count()),
        "Anchor did not follow text after reopening",
    )?;
    editor.execute(Command::UpdateImage {
        id: image_id,
        patch: ImagePatch {
            placement: Some(ImagePlacement::WrapLeft),
            width: Some(144.0),
            height: Some(108.0),
            ..Default::default()
        },
    })?;
    let final_pdf = output.join(format!("document-{number}-edited.pdf"));
    let project = output.join(format!("document-{number}-edited.n1pdf"));
    save_project(&editor.document, &project)?;
    let (_, final_pages, layout2, export2) =
        export_and_reopen(&ctx, &editor.document, &final_pdf, image_id)?;
    Ok(format!(
        "document={number} source_pages={pages} readable_chars={readable} preserved_glyphs={preserved} image_instances={} first_export_pages={first_pages} final_export_pages={final_pages} import_ms={import_ms:.2} layout1_ms={layout1:.2} export1_ms={export1:.2} layout2_ms={layout2:.2} export2_ms={export2:.2} inline_wrap_move_format_undo_redo=true two_pdf_cycles=true independent_text_and_images=true",
        image_count(&editor.document)
    ))
}

fn main() -> CheckResult<()> {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    if args.len() < 3 || args[0] != "--output" {
        return Err("Usage: exercise_document --output OUTPUT_DIR PDF...".into());
    }
    let output = PathBuf::from(&args[1]);
    std::fs::create_dir_all(&output)?;
    let mut results = String::new();
    for (index, input) in args[2..].iter().enumerate() {
        let result = exercise(Path::new(input), &output, index + 1)?;
        println!("{result}");
        results.push_str(&result);
        results.push('\n');
    }
    std::fs::write(output.join("acceptance-results.txt"), results)?;
    Ok(())
}
