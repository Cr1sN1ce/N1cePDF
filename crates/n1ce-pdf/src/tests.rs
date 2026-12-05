use super::*;
use n1ce_core::{
    Document, ImageAsset, ImagePlacement, ImageRef, Inline, Paragraph, TextRun, TextStyle,
};
use pdfium_render::prelude::*;
use std::{io::Cursor, path::PathBuf, sync::Arc};

fn fixture(name: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name)
}
fn native_options() -> ImportOptions {
    ImportOptions {
        ocr: OcrMode::Never,
        ..Default::default()
    }
}

#[test]
fn links_and_images_do_not_block_full_page_text_import() {
    for name in [
        "plain.pdf",
        "ordinary-link.pdf",
        "tagged-link-no-signature.pdf",
        "photo.pdf",
    ] {
        let document = import_pdf(&fixture(name), &native_options()).unwrap();
        assert!(
            document.text().contains("First line of the paragraph"),
            "{name}"
        );
        assert!(document.text().contains("Next paragraph"), "{name}");
        let report = &document.import_report.pages[0];
        assert_eq!(report.native_chars, report.imported_chars, "{name}");
        assert_eq!(
            document.import_report.pages_processed,
            document.import_report.pages_total
        );
        if name.contains("link") {
            assert!(
                document
                    .paragraphs
                    .iter()
                    .flat_map(|p| &p.runs)
                    .any(|r| matches!(r,Inline::Text(t) if t.style.link.is_some())),
                "{name}"
            );
        }
        if name == "photo.pdf" {
            assert_eq!(report.image_count, 1);
        }
    }
}

#[test]
fn nested_form_text_and_image_occurrences_are_editable() {
    let document = import_pdf(&fixture("added-text-saved.pdf"), &native_options()).unwrap();
    assert_eq!(document.text().trim(), "New editable paragraph");
    assert_eq!(
        document.import_report.pages[0].native_chars,
        document.import_report.pages[0].imported_chars
    );
    let document = import_pdf(&fixture("nested-images.pdf"), &native_options()).unwrap();
    assert_eq!(document.import_report.pages[0].image_count, 2);
    let images: Vec<_> = document
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .filter_map(|r| match r {
            Inline::Image(i) => Some(i),
            _ => None,
        })
        .collect();
    assert_eq!(images.len(), 2);
    assert_ne!(images[0].id, images[1].id);
    assert!((images[0].width - 40.0).abs() < 0.1);
    assert!((images[1].height - 30.0).abs() < 0.1);
}

#[test]
fn all_pages_and_source_page_dimensions_are_retained() {
    let document = import_pdf(&fixture("landscape-two-pages.pdf"), &native_options()).unwrap();
    assert_eq!(document.import_report.pages_processed, 2);
    assert_eq!(document.source_pages.len(), 2);
    assert_eq!(document.page.width, 720.0);
    assert_eq!(document.page.height, 360.0);
    assert!(document.text().contains("First source page"));
    assert!(document.text().contains("Second source page"));
    assert!(
        document
            .paragraphs
            .iter()
            .any(|p| p.source_page == Some(1) && p.style.page_break_before)
    );
}

#[test]
fn generated_word_spaces_inherit_typography_and_keep_visible_advance() {
    let document = import_pdf(&fixture("generated-word-spaces.pdf"), &native_options()).unwrap();
    assert!(
        document
            .text()
            .contains("Separate PDF words must remain readable.")
    );
    assert!(document.text().contains("Large heading spaces"));
    for paragraph in &document.paragraphs {
        let mut previous_size = None;
        for run in &paragraph.runs {
            if let Inline::Text(run) = run {
                if run.text.chars().any(char::is_whitespace) {
                    assert!(
                        run.style.size >= 12.0,
                        "Generated spaces must not use PDFium's placeholder 1pt font"
                    );
                    if run.text.chars().all(char::is_whitespace) {
                        assert_eq!(Some(run.style.size), previous_size);
                    }
                }
                previous_size = Some(run.style.size);
            }
        }
    }
    let plan = layout(&document);
    for paragraph in &plan.paragraphs {
        for row in &paragraph.galley.rows {
            for glyph in &row.glyphs {
                if glyph.chr == ' ' {
                    assert!(
                        glyph.advance_width >= 3.0,
                        "Word gap must remain visible in the shared layout"
                    );
                }
            }
        }
    }
    let bytes = export_pdf_bytes(&document, &plan).unwrap();
    let text = extract_pdf_text(&bytes).unwrap();
    assert!(text.contains("Separate PDF words must remain readable."));
    assert!(text.contains("Large heading spaces"));
}

fn image_document() -> Document {
    let mut document = Document::with_text(
        "Первый абзац: Știință și aplicații.\nSecond paragraph with a photograph.",
    );
    document.title = "Roundtrip fixture".into();
    let mut png = Cursor::new(Vec::new());
    image::DynamicImage::ImageRgba8(image::RgbaImage::from_pixel(
        40,
        30,
        image::Rgba([40, 120, 210, 255]),
    ))
    .write_to(&mut png, image::ImageFormat::Png)
    .unwrap();
    document.assets.insert(
        "photo".into(),
        Arc::new(ImageAsset {
            name: "photo.png".into(),
            mime_type: "image/png".into(),
            bytes: png.into_inner(),
            pixel_width: 40,
            pixel_height: 30,
        }),
    );
    let image_id = document.alloc_id();
    document.paragraphs[0].runs.insert(
        0,
        Inline::Image(ImageRef {
            id: image_id,
            asset_id: "photo".into(),
            width: 80.0,
            height: 60.0,
            placement: ImagePlacement::WrapRight,
            ..Default::default()
        }),
    );
    let id = document.alloc_id();
    document.paragraphs.push(Paragraph {
        id,
        runs: vec![Inline::Text(TextRun {
            text: "A retained link".into(),
            style: TextStyle {
                link: Some("https://example.test".into()),
                bold: true,
                ..Default::default()
            },
        })],
        ..Default::default()
    });
    document
}

fn layout(document: &Document) -> n1ce_layout::LayoutPlan {
    let context = egui::Context::default();
    n1ce_layout::install_fonts(&context);
    let mut result = None;
    let mut output = context.run_ui(egui::RawInput::default(), |ui| {
        result = Some(n1ce_layout::layout_document(ui.ctx(), document));
    });
    output.textures_delta.clear();
    result.unwrap()
}

fn assert_editable_content_equal(actual: &Document, expected: &Document) {
    assert_eq!(actual.title, expected.title);
    assert_eq!(actual.page, expected.page);
    assert_eq!(actual.paragraphs.len(), expected.paragraphs.len());
    for (a, b) in actual.paragraphs.iter().zip(&expected.paragraphs) {
        assert_eq!(a.id, b.id);
        assert_eq!(a.runs, b.runs);
        assert_eq!(a.style, b.style);
        assert_eq!(a.page_settings, b.page_settings);
    }
    for (id, asset) in &actual.assets {
        assert_eq!(Some(asset), expected.assets.get(id));
    }
}

#[test]
fn searchable_pdf_reopens_with_exact_model_images_and_formatting() {
    let document = image_document();
    let plan = layout(&document);
    let bytes = export_pdf_bytes(&document, &plan).unwrap();
    let reopened = import_pdf_bytes(&bytes, "different title", &native_options()).unwrap();
    assert_editable_content_equal(&reopened, &document);
    let second = export_pdf_bytes(&reopened, &layout(&reopened)).unwrap();
    assert_editable_content_equal(
        &import_pdf_bytes(&second, "ignored", &native_options()).unwrap(),
        &document,
    );
}

#[test]
fn changed_pdf_does_not_restore_stale_embedded_state() {
    let document = image_document();
    let bytes = export_pdf_bytes(&document, &layout(&document)).unwrap();
    let edited = runtime::with_pdfium(|pdfium| {
        let mut pdf = pdfium.load_pdf_from_byte_slice(&bytes, None)?;
        let font = pdf.fonts_mut().helvetica();
        let mut page = pdf.pages().get(0)?;
        let mut text = PdfPageTextObject::new(&pdf, "External change", font, PdfPoints::new(14.0))?;
        text.translate(PdfPoints::new(30.0), PdfPoints::new(20.0))?;
        page.objects_mut().add_text_object(text)?;
        page.regenerate_content()?;
        Ok(pdf.save_to_bytes()?)
    })
    .unwrap();
    let reopened = import_pdf_bytes(&edited, "Changed", &native_options()).unwrap();
    assert!(reopened.text().contains("External change"));
    assert!(
        reopened
            .import_report
            .warnings
            .iter()
            .any(|w| w.contains("changed outside"))
    );
}

#[test]
fn failed_export_does_not_replace_existing_file() {
    let temporary = tempfile::tempdir().unwrap();
    let path = temporary.path().join("existing.pdf");
    std::fs::write(&path, b"existing file").unwrap();
    let document = image_document();
    let mut plan = layout(&document);
    plan.text.clear();
    assert!(export_pdf(&path, &document, &plan).is_err());
    assert_eq!(std::fs::read(path).unwrap(), b"existing file");
}

#[test]
fn missing_image_page_cannot_be_hidden_by_the_editable_attachment() {
    let temporary = tempfile::tempdir().unwrap();
    let path = temporary.path().join("existing.pdf");
    std::fs::write(&path, b"existing file").unwrap();
    let document = image_document();
    let mut plan = layout(&document);
    plan.images[0].page = plan.pages.len();
    let error = export_pdf(&path, &document, &plan).unwrap_err();
    assert!(error.to_string().contains("nonexistent layout page"));
    assert_eq!(std::fs::read(path).unwrap(), b"existing file");
}

#[test]
fn latin_ligatures_keep_searchable_character_order() {
    let document = Document::with_text("Netflix fi fl ffi ffl autentificare reflectat office");
    let bytes = export_pdf_bytes(&document, &layout(&document)).unwrap();
    let actual = extract_pdf_text(&bytes).unwrap();
    assert_eq!(
        actual.split_whitespace().collect::<String>(),
        document.text().split_whitespace().collect::<String>()
    );
}

#[test]
fn unknown_visible_characters_survive_as_explicit_inline_glyphs() {
    let document = import_pdf(&fixture("unmapped-glyphs.pdf"), &native_options()).unwrap();
    let report = &document.import_report.pages[0];
    assert_eq!(report.preserved_glyphs, 2);
    assert_eq!(
        report.native_chars,
        report.imported_chars + report.preserved_glyphs
    );
    assert!(report.needs_review);
    assert!(report.warnings.iter().any(|w| w.contains("Unicode")));
    assert_eq!(
        document.text().chars().filter(|c| *c == '\u{fffc}').count(),
        2
    );
    let bytes = export_pdf_bytes(&document, &layout(&document)).unwrap();
    assert_editable_content_equal(
        &import_pdf_bytes(&bytes, "glyphs", &native_options()).unwrap(),
        &document,
    );
}

#[test]
fn exported_pdf_never_hides_original_pdf_or_deleted_assets() {
    let mut document = image_document();
    document.source_pdf = Some(Arc::new(std::fs::read(fixture("plain.pdf")).unwrap()));
    document
        .assets
        .insert("removed-photo".into(), document.assets["photo"].clone());
    let bytes = export_pdf_bytes(&document, &layout(&document)).unwrap();
    runtime::with_pdfium(|pdfium| {
        let pdf = pdfium.load_pdf_from_byte_slice(&bytes, None)?;
        let attachment = pdf.attachments().get(0)?.save_to_bytes()?;
        let state = n1ce_core::decode_project(&attachment[PROJECT_MAGIC.len() + 32..]).unwrap();
        assert!(state.source_pdf.is_none());
        assert!(!state.assets.contains_key("removed-photo"));
        assert!(state.assets.contains_key("photo"));
        Ok(())
    })
    .unwrap();
    let reopened = import_pdf_bytes(&bytes, "source", &native_options()).unwrap();
    assert_eq!(
        reopened.source_pdf.as_ref().unwrap().as_slice(),
        bytes.as_slice()
    );
    assert_editable_content_equal(&reopened, &document);
}

#[test]
fn table_merge_spans_pages_and_roundtrips_editable_cells() {
    use n1ce_core::{Position, Selection};

    let mut document = Document::with_text("Before the table");
    let first = document
        .insert_table(document.first_position(), 3, 3)
        .unwrap();
    let cells = document.tables[0].cells.clone();
    for (index, cell) in cells.iter().enumerate() {
        let at = Position {
            paragraph: cell.paragraph,
            offset: 0,
        };
        document
            .replace_inline(Selection::caret(at), &format!("Cell {index}"), None)
            .unwrap();
    }
    let merged = document
        .merge_table_cells(first.paragraph, cells[4].paragraph)
        .unwrap();
    let value: String = (0..88).map(|i| format!("Table line {i:03}\n")).collect();
    document
        .replace_inline(Selection::caret(merged), &value, None)
        .unwrap();
    document.validate().unwrap();
    let plan = layout(&document);
    assert!(plan.pages.len() >= 2);
    assert!(plan.table_cells.iter().any(|c| c.page > 0));
    let bytes = export_pdf_bytes(&document, &plan).unwrap();
    let text = extract_pdf_text(&bytes).unwrap();
    for i in 0..88 {
        assert_eq!(text.matches(&format!("Table line {i:03}")).count(), 1);
    }
    let reopened = import_pdf_bytes(&bytes, "Table", &native_options()).unwrap();
    assert_eq!(reopened.tables, document.tables);
    assert_eq!(reopened.tables[0].cells[0].column_span, 2);
    assert_eq!(reopened.tables[0].cells[0].row_span, 2);
    assert_editable_content_equal(&reopened, &document);
}

#[test]
fn original_page_tree_operations_reopen_with_physical_text_in_order() {
    use PhysicalPageEdit::*;
    let initial = std::fs::read(fixture("landscape-two-pages.pdf")).unwrap();
    let transform = |bytes: &[u8], n, e| edit_physical_page(bytes, n, e, None).unwrap();
    let moved = transform(&initial, 1, MoveEarlier);
    let per_page = |bytes: &[u8]| with_pdfium_for_pages(bytes).unwrap();
    fn with_pdfium_for_pages(bytes: &[u8]) -> crate::Result<Vec<String>> {
        crate::runtime::with_pdfium(|pdfium| {
            let pdf = pdfium.load_pdf_from_byte_slice(bytes, None)?;
            pdf.pages().iter().map(|p| Ok(p.text()?.all())).collect()
        })
    }
    let pages = per_page(&initial);
    assert_eq!(per_page(&moved), vec![pages[1].clone(), pages[0].clone()]);
    let dup = transform(&moved, 0, Duplicate);
    assert_eq!(
        per_page(&dup),
        vec![pages[1].clone(), pages[1].clone(), pages[0].clone()]
    );
    let blank = transform(&dup, 1, InsertBlankAfter);
    assert_eq!(per_page(&blank)[2], "");
    let extracted = transform(&blank, 3, Extract);
    assert_eq!(per_page(&extracted), vec![pages[0].clone()]);
    assert!(edit_physical_page(&extracted, 0, Delete, None).is_err());
    assert_eq!(per_page(&transform(&blank, 2, Delete)), per_page(&dup));
    let source = lopdf::Document::load_mem(&initial).unwrap();
    let rotated = lopdf::Document::load_mem(&transform(&initial, 0, RotateClockwise)).unwrap();
    assert_eq!(source.get_pages(), rotated.get_pages());
    let id = rotated.get_pages()[&1];
    assert_eq!(
        rotated
            .get_dictionary(id)
            .unwrap()
            .get(b"Rotate")
            .unwrap()
            .as_i64()
            .unwrap(),
        90
    );
}

#[test]
fn tagged_link_survives_rotation_and_blank_page_insertion() {
    let initial = std::fs::read(fixture("tagged-link-no-signature.pdf")).unwrap();
    let baseline = lopdf::Document::load_mem(&initial).unwrap();
    let page = baseline.get_pages()[&1];
    let annots = baseline
        .get_dictionary(page)
        .unwrap()
        .get(b"Annots")
        .unwrap()
        .clone();
    let tagged = edit_physical_page(&initial, 0, PhysicalPageEdit::RotateClockwise, None).unwrap();
    let inserted =
        edit_physical_page(&tagged, 0, PhysicalPageEdit::InsertBlankAfter, None).unwrap();
    let after = lopdf::Document::load_mem(&inserted).unwrap();
    assert_eq!(after.get_pages()[&1], page);
    assert_eq!(
        after.get_dictionary(page).unwrap().get(b"Annots").unwrap(),
        &annots
    );
    for a in annots.as_array().unwrap() {
        let id = a.as_reference().unwrap();
        assert_eq!(
            baseline.get_object(id).unwrap(),
            after.get_object(id).unwrap()
        );
    }
    assert_eq!(
        inspect_pdf(&initial).unwrap().links,
        inspect_pdf(&inserted).unwrap().links
    );
}

#[test]
fn inserting_pdf_keeps_resources_and_page_text() {
    let bytes = std::fs::read(fixture("landscape-two-pages.pdf")).unwrap();
    // Use a minimal secondary catalog; global outlines or form resources require a catalog merge.
    let mut second = lopdf::Document::load_mem(&bytes).unwrap();
    let pages = second.catalog().unwrap().get(b"Pages").unwrap().clone();
    *second.catalog_mut().unwrap() = lopdf::dictionary! {"Type"=>"Catalog","Pages"=>pages};
    let mut src = Vec::new();
    second.save_to(&mut src).unwrap();
    let joined =
        edit_physical_page(&bytes, 0, PhysicalPageEdit::InsertPdfAfter, Some(&src)).unwrap();
    assert_eq!(inspect_pdf(&joined).unwrap().pages, 4);
    let text = extract_pdf_text(&joined).unwrap();
    assert_eq!(text.matches("First source page").count(), 2);
    assert_eq!(text.matches("Second source page").count(), 2);
}

#[test]
fn outline_navigation_preserves_nested_duplicate_titles_and_local_actions() {
    use lopdf::{Object, dictionary};
    let mut doc = lopdf::Document::load(fixture("landscape-two-pages.pdf")).unwrap();
    let pages = doc.get_pages();
    let root = doc.new_object_id();
    let a = doc.new_object_id();
    let child = doc.new_object_id();
    doc.objects.insert(
        root,
        dictionary! {"Type"=>"Outlines","First"=>a,"Last"=>a,"Count"=>2}.into(),
    );
    doc.objects.insert(a,dictionary!{"Title"=>Object::string_literal("Topic"),"Parent"=>root,"First"=>child,"Last"=>child,"Count"=>1,
        "Dest"=>vec![Object::Reference(pages[&1]),Object::Name(b"Fit".to_vec())]}.into());
    doc.objects.insert(child,dictionary!{"Title"=>Object::string_literal("Topic"),"Parent"=>a,
        "A"=>dictionary!{"S"=>"GoTo","D"=>vec![Object::Reference(pages[&2]),Object::Name(b"Fit".to_vec())]}}.into());
    doc.catalog_mut().unwrap().set("Outlines", root);
    let mut bytes = Vec::new();
    doc.save_to(&mut bytes).unwrap();
    let info = source_info(&bytes).unwrap();
    assert_eq!(
        info.bookmarks,
        vec![(0, "Topic".into(), Some(0)), (1, "Topic".into(), Some(1))]
    );
}

#[test]
fn rotation_is_incremental_and_refuses_a_signed_document() {
    let initial = std::fs::read(fixture("landscape-two-pages.pdf")).unwrap();
    let result = edit_physical_page(&initial, 1, PhysicalPageEdit::RotateClockwise, None).unwrap();
    assert!(result.starts_with(&initial));
    let mut signed = lopdf::Document::load_mem(&initial).unwrap();
    let id=signed.add_object(lopdf::dictionary!{"Type"=>"Sig","ByteRange"=>vec![0.into(),1.into(),2.into(),3.into()],"Contents"=>lopdf::Object::string_literal("signature")});
    signed
        .catalog_mut()
        .unwrap()
        .set("Perms", lopdf::dictionary! {"DocMDP"=>id});
    let mut bytes = Vec::new();
    signed.save_to(&mut bytes).unwrap();
    assert!(edit_physical_page(&bytes, 0, PhysicalPageEdit::RotateClockwise, None).is_err());
}

#[test]
fn source_checkbox_round_trip_preserves_appearances_and_readonly_field() {
    let original = std::fs::read(fixture("checkbox-form.pdf")).unwrap();
    let fields = page_fields(&original, 0).unwrap();
    assert_eq!(fields.checkboxes.len(), 1);
    assert_eq!(fields.restrictions.len(), 1);
    let consent = &fields.checkboxes[0];
    assert_eq!(consent.label, "Consent");
    assert!(!consent.checked);
    let change = |bytes: &[u8], checked| {
        edit_physical_page(
            bytes,
            0,
            PhysicalPageEdit::SetCheckbox {
                widget: consent.widget,
                checked,
            },
            None,
        )
        .unwrap()
    };
    let checked = change(&original, true);
    assert!(checked.starts_with(&original));
    assert!(page_fields(&checked, 0).unwrap().checkboxes[0].checked);
    let before = render_source_page(&original, 0, 400).unwrap().rgba;
    assert_ne!(before, render_source_page(&checked, 0, 400).unwrap().rgba);
    let cleared = change(&checked, false);
    assert_eq!(before, render_source_page(&cleared, 0, 400).unwrap().rgba);
    let a = lopdf::Document::load_mem(&original).unwrap();
    let b = lopdf::Document::load_mem(&checked).unwrap();
    for (&id, obj) in &a.objects {
        if id != consent.widget
            && !obj.as_dict().is_ok_and(|d| {
                d.get(b"Type")
                    .and_then(lopdf::Object::as_name)
                    .is_ok_and(|name| name == b"XRef")
            })
        {
            assert_eq!(
                obj,
                b.get_object(id).unwrap(),
                "unexpected change to {id:?}"
            );
        }
    }
}

#[test]
fn sibling_widgets_follow_parent_checkbox_value_and_keep_default() {
    use lopdf::{Object, dictionary};
    let bytes = std::fs::read(fixture("checkbox-form.pdf")).unwrap();
    let original = page_fields(&bytes, 0).unwrap().checkboxes[0].widget;
    let mut doc = lopdf::Document::load_mem(&bytes).unwrap();
    let page = doc.page_iter().next().unwrap();
    let mut widget = doc.get_dictionary(original).unwrap().clone();
    for key in [b"V".as_slice(), b"FT", b"Ff", b"T", b"DV"] {
        widget.remove(key);
    }
    widget.set("Parent", original);
    let a = doc.add_object(widget.clone());
    let b = doc.add_object(widget);
    let children = vec![Object::Reference(a), Object::Reference(b)];
    doc.set_object(original,dictionary!{
        "FT"=>"Btn","T"=>Object::string_literal("Shared"),"Kids"=>Object::Array(children.clone()),"V"=>"Off","DV"=>"Off"
    });
    doc.get_dictionary_mut(page)
        .unwrap()
        .set("Annots", Object::Array(children));
    let mut source = Vec::new();
    doc.save_to(&mut source).unwrap();
    let output = edit_physical_page(
        &source,
        0,
        PhysicalPageEdit::SetCheckbox {
            widget: b,
            checked: true,
        },
        None,
    )
    .unwrap();
    let fields = page_fields(&output, 0).unwrap();
    assert_eq!(fields.checkboxes.len(), 2);
    assert!(fields.checkboxes.iter().all(|f| f.checked));
    let reopened = lopdf::Document::load_mem(&output).unwrap();
    assert_eq!(
        reopened
            .get_dictionary(original)
            .unwrap()
            .get(b"DV")
            .unwrap()
            .as_name()
            .unwrap(),
        b"Off"
    );
}
