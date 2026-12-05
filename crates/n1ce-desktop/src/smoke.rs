//! A packaged application check. Exercises the real egui surface without an OS window.
use crate::{N1ceApp, model::rich_selection};
use anyhow::{Context, Result, ensure};
use eframe::egui::{self, Event, Pos2, Rect, Vec2};
use n1ce_core::{Command, Document, ImagePatch, ImagePlacement, Position, Selection};
use std::{io::Cursor, path::Path};

pub(crate) fn frame(ctx: &egui::Context, app: &mut N1ceApp, events: Vec<Event>) -> usize {
    let input = egui::RawInput {
        screen_rect: Some(Rect::from_min_size(Pos2::ZERO, Vec2::new(1200.0, 850.0))),
        events,
        ..Default::default()
    };
    let mut output = ctx.run_ui(input, |ui| app.show(ui));
    let shapes = output.shapes.len();
    // This harness intentionally does not own a GPU texture manager.
    output.textures_delta.clear();
    shapes
}

pub(crate) fn test_image() -> Result<Vec<u8>> {
    let image = image::RgbaImage::from_fn(96, 64, |x, y| {
        image::Rgba([40 + (x * 2) as u8, 70 + y as u8, 180, 255])
    });
    let mut bytes = Cursor::new(Vec::new());
    image::DynamicImage::ImageRgba8(image).write_to(&mut bytes, image::ImageFormat::Png)?;
    Ok(bytes.into_inner())
}

pub fn run_and_report(directory: &Path) -> bool {
    if let Err(error) = std::fs::create_dir_all(directory) {
        eprintln!("Could not create self-test directory: {error}");
        return false;
    }
    let result = run(directory);
    let (success, report) = match result {
        Ok(report) => (true, report),
        Err(error) => (
            false,
            serde_json::json!({
                "status": "failed",
                "version": env!("CARGO_PKG_VERSION"),
                "platform": std::env::consts::OS,
                "error": format!("{error:#}")
            }),
        ),
    };
    match std::fs::write(
        directory.join("self-test.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    ) {
        Ok(()) => success,
        Err(error) => {
            eprintln!("Could not write self-test report: {error}");
            false
        }
    }
}

fn run(directory: &Path) -> Result<serde_json::Value> {
    n1ce_pdf::runtime_available().context("Packaged PDFium is unavailable")?;
    let languages = n1ce_pdf::discover_ocr_languages(&n1ce_pdf::ImportOptions::default())
        .context("Packaged Tesseract is unavailable")?;
    ensure!(
        languages.iter().any(|language| language == "eng"),
        "English OCR data is missing"
    );
    let checkbox_source = include_bytes!("../../n1ce-pdf/tests/fixtures/checkbox-form.pdf");
    let fields = n1ce_pdf::page_fields(checkbox_source, 0)?;
    ensure!(
        fields.checkboxes.len() == 1 && fields.restrictions.len() == 1,
        "Checkbox/read-only inventory"
    );
    let filled = n1ce_pdf::edit_physical_page(
        checkbox_source,
        0,
        n1ce_pdf::PhysicalPageEdit::SetCheckbox {
            widget: fields.checkboxes[0].widget,
            checked: true,
        },
        None,
    )?;
    let filled_file = directory.join("checkbox-filled.pdf");
    n1ce_core::atomic_write(&filled_file, &filled)?;
    let reopened = std::fs::read(filled_file)?;
    ensure!(
        n1ce_pdf::page_fields(&reopened, 0)?.checkboxes[0].checked
            && reopened.starts_with(checkbox_source),
        "Checkbox incremental round trip"
    );
    ensure!(
        n1ce_pdf::render_source_page(checkbox_source, 0, 400)?.rgba
            != n1ce_pdf::render_source_page(&reopened, 0, 400)?.rgba,
        "Checked widget did not render"
    );
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    let mut document = Document::with_text(&format!(
        "First editable paragraph. {}\nSecond paragraph for continuous editing.\nРусский текст. Țară, școală, înger.",
        "Text wraps around an anchored image and remains searchable. ".repeat(16)
    ));
    document.title = "N1cePDF self test".into();
    app.replace_document(document, None);
    ensure!(
        frame(&ctx, &mut app, vec![]) > 0,
        "The desktop surface did not paint"
    );

    // A single caret/selection edits across paragraph boundaries.
    let first = app.editor.document.paragraphs[0].id;
    let second = app.editor.document.paragraphs[1].id;
    let original = app.editor.document.text();
    let selection = Selection {
        anchor: Position {
            paragraph: first,
            offset: 5,
        },
        focus: Position {
            paragraph: second,
            offset: 6,
        },
    };
    app.editor.set_selection(selection)?;
    app.rich.select(rich_selection(selection));
    frame(&ctx, &mut app, vec![]);
    frame(
        &ctx,
        &mut app,
        vec![Event::Text("continuous replacement".into())],
    );
    ensure!(
        app.editor
            .document
            .text()
            .contains("continuous replacement"),
        "Real egui text input did not update the document"
    );
    ensure!(
        app.editor.document.paragraphs.len() == 2,
        "Cross-paragraph selection did not join paragraphs"
    );
    app.undo();
    ensure!(
        app.editor.document.text() == original,
        "Undo did not restore the entire cross-paragraph edit"
    );
    app.redo();
    ensure!(
        app.editor
            .document
            .text()
            .contains("continuous replacement"),
        "Redo did not restore the edit"
    );
    app.undo();

    let insertion = Selection::caret(Position {
        paragraph: first,
        offset: 26,
    });
    app.editor.set_selection(insertion)?;
    app.rich.select(rich_selection(insertion));
    frame(&ctx, &mut app, vec![]);
    app.insert_image_bytes(test_image()?, "self-test.png".into())?;
    let image = app
        .selected_image
        .context("Inserted image was not selected")?;
    app.command(Command::UpdateImage {
        id: image,
        patch: ImagePatch {
            placement: Some(ImagePlacement::WrapRight),
            width: Some(150.0),
            height: Some(100.0),
            ..Default::default()
        },
    });
    frame(&ctx, &mut app, vec![]);
    let first_layout = app.plan.as_ref().context("No document layout")?;
    ensure!(
        first_layout.images.len() == 1,
        "Inserted image was not laid out"
    );
    ensure!(
        first_layout.images[0].placement == ImagePlacement::WrapRight,
        "Image formatting did not reach layout"
    );
    ensure!(
        app.error.is_none(),
        "Desktop surfaced an error: {:?}",
        app.error
    );

    let project = directory.join("editable-document.n1pdf");
    let pdf = directory.join("editable-document.pdf");
    n1ce_core::save_project(&app.editor.document, &project)?;
    let loaded_project = n1ce_core::load_project(&project)?;
    ensure!(
        loaded_project == app.editor.document,
        "Project round trip lost model data"
    );
    n1ce_pdf::export_pdf(&pdf, &app.editor.document, first_layout)?;
    let pdf_bytes = std::fs::read(&pdf)?;
    let searchable = n1ce_pdf::extract_pdf_text(&pdf_bytes)?;
    for expected in [
        "First editable paragraph",
        "Second paragraph",
        "Русский",
        "Țară",
    ] {
        ensure!(
            searchable.contains(expected),
            "Exported PDF searchable layer is missing {expected}"
        );
    }
    let rendered = n1ce_pdf::render_source_page(&pdf_bytes, 0, 800)?;
    ensure!(
        rendered.width > 0
            && rendered.height > 0
            && rendered.rgba.len() == rendered.width as usize * rendered.height as usize * 4,
        "Exported PDF did not render"
    );
    let mut reopened = n1ce_pdf::import_pdf(&pdf, &n1ce_pdf::ImportOptions::default())?;
    ensure!(
        reopened.text() == app.editor.document.text(),
        "Reopening own PDF lost text"
    );
    ensure!(
        reopened.image(image).is_some(),
        "Reopening own PDF lost the image"
    );
    let end = reopened.last_position();
    reopened.replace_inline(Selection::caret(end), " SECOND SAVE", None)?;
    app.replace_document(reopened, Some(project.clone()));
    frame(&ctx, &mut app, vec![]);
    n1ce_core::save_project(&app.editor.document, &project)?;
    n1ce_pdf::export_pdf(
        &directory.join("second-save.pdf"),
        &app.editor.document,
        app.plan.as_ref().unwrap(),
    )?;
    let second = n1ce_pdf::import_pdf(
        &directory.join("second-save.pdf"),
        &n1ce_pdf::ImportOptions::default(),
    )?;
    ensure!(
        second.text().contains("SECOND SAVE") && second.image(image).is_some(),
        "Second save/reopen did not preserve editable content"
    );

    Ok(serde_json::json!({
        "status": "passed",
        "version": env!("CARGO_PKG_VERSION"),
        "platform": std::env::consts::OS,
        "ocr_languages": languages,
        "source_checkbox_round_trip": "passed",
        "checks": [
            "packaged PDFium load", "Tesseract and English language data",
            "real egui cross-paragraph text input", "unified undo and redo",
            "inline image insertion and wrapping", "project model round trip",
            "searchable Unicode PDF text", "PDFium renders exported PDF",
            "two consecutive editable PDF save/reopen cycles"
        ],
        "pages": app.plan.as_ref().map_or(0, |plan| plan.pages.len()),
        "output_directory": directory
    }))
}

/// Private acceptance entry point. The report contains counts, not source text.
pub fn table_files(directory: &Path, inputs: &[std::ffi::OsString]) -> bool {
    let result = (|| -> Result<Vec<serde_json::Value>> {
        std::fs::create_dir_all(directory)?;
        ensure!(!inputs.is_empty(), "Provide at least one source PDF");
        let mut results = Vec::new();
        for (i, file) in inputs.iter().enumerate() {
            let source = std::path::PathBuf::from(file);
            let before = std::fs::read(&source)?;
            let ctx = egui::Context::default();
            let mut app = N1ceApp::new(&ctx, Some(source.clone()));
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(45);
            loop {
                frame(&ctx, &mut app, vec![]);
                if app.editor.document.source_pdf.is_some() {
                    break;
                }
                ensure!(
                    std::time::Instant::now() < deadline,
                    "Source import timed out"
                );
                std::thread::sleep(std::time::Duration::from_millis(15));
            }
            app.import_report_open = false;
            let imported = app.editor.document.tables.len();
            let imported_merges = app
                .editor
                .document
                .tables
                .iter()
                .flat_map(|t| &t.cells)
                .filter(|c| c.row_span > 1 || c.column_span > 1)
                .count();
            let last = app.editor.document.last_position();
            let at = if app.editor.document.table_for(last.paragraph).is_none() {
                last
            } else {
                app.editor.document.first_position()
            };
            let anchor = app
                .editor
                .transact("Insert test table", |doc| doc.insert_table(at, 3, 3))?;
            let end = app
                .editor
                .document
                .table_for(anchor.paragraph)
                .unwrap()
                .cells[4]
                .paragraph;
            let merged = app.editor.transact("Merge test cells", |doc| {
                doc.merge_table_cells(anchor.paragraph, end)
            })?;
            ensure!(imported > 0, "No existing table imported");
            ensure!(
                app.editor
                    .document
                    .table_for(merged.paragraph)
                    .unwrap()
                    .cells[0]
                    .row_span
                    == 2,
                "The new merged cell did not retain its span"
            );
            let table = &app.editor.document.tables[0];
            let width = |cell: &n1ce_core::TableCell| {
                table.columns[cell.column..cell.column + cell.column_span]
                    .iter()
                    .sum::<f32>()
            };
            let imported_cell = table
                .cells
                .iter()
                .max_by(|a, b| width(a).total_cmp(&width(b)))
                .context("Imported table has no cells")?
                .paragraph;
            let at = Position {
                paragraph: imported_cell,
                offset: app
                    .editor
                    .document
                    .paragraph(imported_cell)
                    .unwrap()
                    .char_len(),
            };
            let sel = Selection::caret(at);
            app.editor.set_selection(sel)?;
            app.rich.select(rich_selection(sel));
            frame(&ctx, &mut app, vec![]);
            let lines = (0..100)
                .map(|i| format!("N1CEline{i:03}."))
                .collect::<Vec<_>>();
            frame(
                &ctx,
                &mut app,
                vec![Event::Paste(format!("\n{}", lines.join("\n")))],
            );
            let edited = app
                .editor
                .document
                .paragraph(imported_cell)
                .context("Missing cell")?
                .text();
            ensure!(
                lines.iter().all(|line| edited.contains(line)),
                "Editor did not apply the entire paste to one cell ({} characters, {:?})",
                edited.len(),
                app.error
            );
            let plan = app.plan.as_ref().context("Missing table layout")?;
            let cell_pages: std::collections::BTreeSet<_> = plan
                .text
                .iter()
                .filter(|r| r.text.contains("N1CEline"))
                .map(|r| r.page)
                .collect();
            ensure!(
                cell_pages.len() > 1,
                "Expanded cell did not paginate: source tables {imported}, document pages {}, matched pages {:?}",
                plan.pages.len(),
                cell_pages
            );
            let project = directory.join(format!("table-{}.n1pdf", i + 1));
            n1ce_core::save_project(&app.editor.document, &project)?;
            ensure!(
                n1ce_core::load_project(&project)?.tables == app.editor.document.tables,
                "Project reload lost merged cells"
            );
            let name = directory.join(format!("table-{}.pdf", i + 1));
            n1ce_pdf::export_pdf(&name, &app.editor.document, plan)?;
            let pdf = std::fs::read(name)?;
            let searchable = n1ce_pdf::extract_pdf_text(&pdf)?;
            ensure!(
                lines
                    .iter()
                    .all(|line| searchable.matches(line).count() == 1),
                "Export lost or duplicated cell text"
            );
            let reopened =
                n1ce_pdf::import_pdf_bytes(&pdf, "Reopen", &n1ce_pdf::ImportOptions::default())?;
            ensure!(
                reopened.tables == app.editor.document.tables,
                "Reopen lost table structure"
            );
            ensure!(before == std::fs::read(&source)?, "Source PDF changed");
            results.push(serde_json::json!({"document":i+1,"imported_tables":imported,
                "imported_merged_cells":imported_merges,"cell_pages":cell_pages.len(),"export_pages":plan.pages.len()}));
        }
        Ok(results)
    })();
    match result {
        Ok(results) => std::fs::write(
            directory.join("table-test.json"),
            serde_json::to_vec_pretty(&results).unwrap(),
        )
        .is_ok(),
        Err(error) => {
            let _ = std::fs::write(directory.join("table-test-error.txt"), format!("{error:#}"));
            false
        }
    }
}
