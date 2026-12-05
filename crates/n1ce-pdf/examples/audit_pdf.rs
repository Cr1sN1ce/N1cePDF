//! Local acceptance helper. Prints aggregate coverage only, never document text.
use n1ce_pdf::{ImportOptions, OcrMode, export_pdf_bytes, import_pdf, import_pdf_bytes};
use std::path::Path;

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let options = ImportOptions {
        ocr: OcrMode::Never,
        ..Default::default()
    };
    for argument in std::env::args_os().skip(1) {
        let document = import_pdf(Path::new(&argument), &options)?;
        println!(
            "pages={}/{} paragraphs={} source_sizes={:?}",
            document.import_report.pages_processed,
            document.import_report.pages_total,
            document.paragraphs.len(),
            document
                .source_pages
                .iter()
                .map(|p| (p.width, p.height))
                .collect::<Vec<_>>()
        );
        for report in &document.import_report.pages {
            println!(
                "page={} native={} imported={} preserved_glyphs={} ocr={} images={} review={} warnings={}",
                report.page_index + 1,
                report.native_chars,
                report.imported_chars,
                report.preserved_glyphs,
                report.ocr_chars,
                report.image_count,
                report.needs_review,
                report.warnings.len()
            );
        }
        println!(
            "protected_regions={}",
            document.import_report.omitted_regions.len()
        );
        let context = egui::Context::default();
        n1ce_layout::install_fonts(&context);
        let mut plan = None;
        let mut output = context.run_ui(egui::RawInput::default(), |ui| {
            plan = Some(n1ce_layout::layout_document(ui.ctx(), &document))
        });
        output.textures_delta.clear();
        let plan = plan.unwrap();
        let bytes = export_pdf_bytes(&document, &plan)?;
        let reopened = import_pdf_bytes(&bytes, "roundtrip", &options)?;
        let same = reopened.title == document.title
            && reopened.page == document.page
            && reopened.paragraphs.len() == document.paragraphs.len()
            && reopened
                .paragraphs
                .iter()
                .zip(&document.paragraphs)
                .all(|(a, b)| {
                    a.id == b.id
                        && a.runs == b.runs
                        && a.style == b.style
                        && a.page_settings == b.page_settings
                })
            && reopened
                .assets
                .iter()
                .all(|(id, asset)| document.assets.get(id) == Some(asset));
        println!(
            "export_pages={} exported_bytes={} exact_editable_content_roundtrip={}",
            plan.pages.len(),
            bytes.len(),
            same
        );
        if !same {
            return Err("Editable model did not survive PDF roundtrip".into());
        }
    }
    Ok(())
}
