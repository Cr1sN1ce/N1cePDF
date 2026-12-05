use n1ce_core::*;
use std::{
    collections::BTreeMap,
    io::{Cursor, Read, Write},
    sync::Arc,
};

fn position(doc: &Document, paragraph: usize, offset: usize) -> Position {
    Position {
        paragraph: doc.paragraphs[paragraph].id,
        offset,
    }
}

fn range(doc: &Document, a: (usize, usize), b: (usize, usize)) -> Selection {
    Selection {
        anchor: position(doc, a.0, a.1),
        focus: position(doc, b.0, b.1),
    }
}

fn image_asset() -> Arc<ImageAsset> {
    Arc::new(ImageAsset {
        name: "photo.png".into(),
        mime_type: "image/png".into(),
        bytes: vec![137, 80, 78, 71, 13, 10, 26, 10],
        pixel_width: 80,
        pixel_height: 60,
    })
}

fn add_image(editor: &mut Editor, paragraph: usize, offset: usize) -> u64 {
    let at = position(&editor.document, paragraph, offset);
    editor
        .transact("Insert image", |doc| {
            doc.assets.insert("photo".into(), image_asset());
            let id = doc.alloc_id();
            doc.insert_image(
                at,
                ImageRef {
                    id,
                    asset_id: "photo".into(),
                    width: 80.0,
                    height: 60.0,
                    alt: "Test photograph".into(),
                    ..ImageRef::default()
                },
            )?;
            Ok(id)
        })
        .unwrap()
}

#[test]
fn replacement_crosses_three_paragraphs_and_preserves_suffix_style() {
    let mut document = Document::with_text("Привет мир\nmiddle\nSalut prieteni");
    let end_id = document.paragraphs[2].id;
    if let Inline::Text(run) = &mut document.paragraphs[2].runs[0] {
        run.style.italic = true;
    }
    let mut editor = Editor::new(document).unwrap();
    // A reversed selection must be ordered by paragraph position, not ID.
    let selection = range(&editor.document, (2, 6), (0, 7));
    let at = editor
        .execute(Command::Replace {
            range: selection,
            text: "друг\nBună ".into(),
        })
        .unwrap();
    assert_eq!(editor.document.text(), "Привет друг\nBună prieteni");
    assert_eq!(editor.document.paragraphs.len(), 2);
    assert_eq!(at.paragraph, end_id);
    assert_eq!(at.offset, 5);
    assert!(matches!(editor.document.paragraphs[1].runs.last(),
        Some(Inline::Text(run)) if run.style.italic && run.text == "prieteni"));
    assert!(editor.undo());
    assert_eq!(editor.document.text(), "Привет мир\nmiddle\nSalut prieteni");
    assert!(editor.redo());
    assert_eq!(editor.document.text(), "Привет друг\nBună prieteni");
}

#[test]
fn split_join_and_backflow_do_not_leave_empty_continuation_paragraphs() {
    let mut editor = Editor::new(Document::with_text("abcdef")).unwrap();
    let original_id = editor.document.paragraphs[0].id;
    editor
        .execute(Command::Split {
            at: position(&editor.document, 0, 3),
        })
        .unwrap();
    assert_eq!(editor.document.text(), "abc\ndef");
    let selection = range(&editor.document, (0, 3), (1, 0));
    editor
        .execute(Command::Replace {
            range: selection,
            text: String::new(),
        })
        .unwrap();
    assert_eq!(editor.document.paragraphs.len(), 1);
    assert_eq!(editor.document.paragraphs[0].id, original_id);
    assert_eq!(editor.document.text(), "abcdef");
}

#[test]
fn rich_editor_soft_line_break_stays_in_one_paragraph() {
    let mut editor = Editor::new(Document::with_text("beforeafter")).unwrap();
    editor
        .execute(Command::ReplaceInline {
            range: Selection::caret(position(&editor.document, 0, 6)),
            text: "\n".into(),
        })
        .unwrap();
    assert_eq!(editor.document.paragraphs.len(), 1);
    assert_eq!(editor.document.text(), "before\nafter");
    editor.document.validate().unwrap();
}

#[test]
fn image_anchor_moves_with_inserted_text_and_survives_paragraph_split() {
    let mut editor = Editor::new(Document::with_text("αβγδε\nNext")).unwrap();
    let id = add_image(&mut editor, 0, 3);
    let first_id = editor.document.paragraphs[0].id;
    editor
        .execute(Command::ReplaceInline {
            range: Selection::caret(Position {
                paragraph: first_id,
                offset: 1,
            }),
            text: "Ж🙂".into(),
        })
        .unwrap();
    assert_eq!(editor.document.image_position(id).unwrap().offset, 5);
    editor
        .execute(Command::Split {
            at: Position {
                paragraph: first_id,
                offset: 2,
            },
        })
        .unwrap();
    let anchor = editor.document.image_position(id).unwrap();
    assert_ne!(anchor.paragraph, first_id);
    assert_eq!(anchor.offset, 3);
    assert_eq!(editor.document.image(id).unwrap().alt, "Test photograph");
}

#[test]
fn move_and_resize_image_after_text_edit_uses_current_anchor() {
    let mut editor = Editor::new(Document::with_text("first\nsecond")).unwrap();
    let id = add_image(&mut editor, 0, 2);
    editor
        .execute(Command::ReplaceInline {
            range: Selection::caret(position(&editor.document, 0, 0)),
            text: "new ".into(),
        })
        .unwrap();
    editor
        .execute(Command::MoveImage {
            id,
            to: position(&editor.document, 1, 3),
        })
        .unwrap();
    let anchor = editor.document.image_position(id).unwrap();
    assert_eq!(anchor, position(&editor.document, 1, 3));
    editor
        .execute(Command::UpdateImage {
            id,
            patch: ImagePatch {
                width: Some(145.0),
                height: Some(100.0),
                placement: Some(ImagePlacement::WrapRight),
                ..ImagePatch::default()
            },
        })
        .unwrap();
    assert_eq!(
        editor.document.image(id).unwrap().placement,
        ImagePlacement::WrapRight
    );
    assert_eq!(editor.document.image(id).unwrap().width, 145.0);
    assert_eq!(editor.document.text(), "new first\nsec\u{fffc}ond");
    assert!(editor.undo());
    assert_eq!(editor.document.image(id).unwrap().width, 80.0);
    assert!(editor.undo());
    assert_eq!(editor.document.image_position(id).unwrap().offset, 6);
}

#[test]
fn failed_transaction_preserves_draft_assets_selection_and_history() {
    let mut editor = Editor::new(Document::with_text("Keep this draft")).unwrap();
    let before = editor.document.clone();
    let selection = editor.selection;
    let result: Result<()> = editor.transact("Bad import", |doc| {
        doc.assets
            .insert("incomplete".into(), Arc::new(ImageAsset::default()));
        doc.paragraphs.clear();
        Ok(())
    });
    assert!(result.is_err());
    assert_eq!(editor.document, before);
    assert_eq!(editor.selection, selection);
    assert!(!editor.can_undo());
    assert!(!editor.is_dirty());
}

#[test]
fn invalid_image_format_does_not_replace_current_image() {
    let mut editor = Editor::new(Document::with_text("Text")).unwrap();
    let id = add_image(&mut editor, 0, 2);
    editor.set_clean();
    let before = editor.document.clone();
    assert!(
        editor
            .execute(Command::UpdateImage {
                id,
                patch: ImagePatch {
                    width: Some(-200.0),
                    ..ImagePatch::default()
                }
            })
            .is_err()
    );
    assert_eq!(editor.document, before);
    assert!(!editor.is_dirty());
}

#[test]
fn formatting_crosses_paragraphs_and_does_not_delete_images() {
    let mut editor = Editor::new(Document::with_text("one two\nthree four")).unwrap();
    let id = add_image(&mut editor, 0, 4);
    let text = editor.document.text();
    let selection = range(&editor.document, (0, 2), (1, 5));
    editor
        .execute(Command::Format {
            range: selection,
            patch: StylePatch {
                bold: Some(true),
                link: Some(Some("https://example.test".into())),
                ..StylePatch::default()
            },
        })
        .unwrap();
    assert_eq!(editor.document.text(), text);
    assert!(editor.document.image(id).is_some());
    assert_eq!(editor.document.paragraphs[1].runs.len(), 2);
    assert!(matches!(&editor.document.paragraphs[1].runs[0],
        Inline::Text(run) if run.text == "three" && run.style.bold && run.style.link.is_some()));
    assert!(editor.undo());
    assert_eq!(editor.document.text(), text);
}

#[test]
fn typing_group_is_one_undo_step_and_new_branch_discards_redo() {
    let mut editor = Editor::default();
    for (index, character) in ["a", "b", "c"].into_iter().enumerate() {
        editor
            .execute_grouped(
                Command::ReplaceInline {
                    range: editor.selection,
                    text: character.into(),
                },
                index == 0,
            )
            .unwrap();
    }
    assert_eq!(editor.document.text(), "abc");
    editor.set_clean();
    assert!(!editor.is_dirty());
    assert!(editor.undo());
    assert_eq!(editor.document.text(), "");
    assert!(!editor.can_undo());
    assert!(editor.is_dirty());
    assert!(editor.redo());
    assert!(!editor.is_dirty());
    assert!(editor.undo());
    editor
        .execute(Command::ReplaceInline {
            range: editor.selection,
            text: "different".into(),
        })
        .unwrap();
    assert!(!editor.can_redo());
    assert!(editor.is_dirty());
}

#[test]
fn multiline_rich_paste_is_one_undo_step_across_replace_and_split() {
    let mut editor = Editor::new(Document::with_text("before after")).unwrap();
    editor
        .set_selection(Selection::caret(position(&editor.document, 0, 7)))
        .unwrap();
    editor
        .execute_grouped(
            Command::ReplaceInline {
                range: editor.selection,
                text: "one".into(),
            },
            true,
        )
        .unwrap();
    editor
        .execute_grouped(
            Command::Split {
                at: editor.selection.focus,
            },
            false,
        )
        .unwrap();
    editor
        .execute_grouped(
            Command::ReplaceInline {
                range: editor.selection,
                text: "two".into(),
            },
            false,
        )
        .unwrap();
    assert_eq!(editor.document.text(), "before one\ntwoafter");
    assert!(editor.undo());
    assert_eq!(editor.document.text(), "before after");
    assert!(!editor.can_undo());
}

#[test]
fn undo_shares_source_pdf_and_immutable_image_bytes() {
    let mut document = Document::with_text("hello");
    let original = Arc::new(vec![7; 1024 * 1024]);
    document.source_pdf = Some(original.clone());
    let mut editor = Editor::new(document).unwrap();
    add_image(&mut editor, 0, 2);
    let asset = editor.document.assets["photo"].clone();
    editor
        .execute(Command::ReplaceInline {
            range: editor.selection,
            text: "X".into(),
        })
        .unwrap();
    editor.undo();
    assert!(Arc::ptr_eq(
        editor.document.source_pdf.as_ref().unwrap(),
        &original
    ));
    assert!(Arc::ptr_eq(&editor.document.assets["photo"], &asset));
}

#[test]
fn rich_copy_paste_keeps_styles_and_allocates_new_image_identity() {
    let mut editor = Editor::new(Document::with_text("first\nsecond")).unwrap();
    let id = add_image(&mut editor, 0, 2);
    let selection = range(&editor.document, (0, 1), (1, 3));
    editor
        .execute(Command::Format {
            range: selection,
            patch: StylePatch {
                italic: Some(true),
                ..StylePatch::default()
            },
        })
        .unwrap();
    let fragment = editor.document.copy_range(selection).unwrap();
    let at = editor.document.last_position();
    editor
        .paste_fragment(Selection::caret(at), &fragment)
        .unwrap();
    let images: Vec<_> = editor
        .document
        .paragraphs
        .iter()
        .flat_map(|p| &p.runs)
        .filter_map(|r| {
            if let Inline::Image(image) = r {
                Some(image.id)
            } else {
                None
            }
        })
        .collect();
    assert_eq!(images.len(), 2);
    assert!(images.contains(&id));
    assert_ne!(images[0], images[1]);
    assert_eq!(editor.document.assets.len(), 1);
    editor.document.validate().unwrap();
}

#[test]
fn grapheme_navigation_does_not_split_combining_or_family_emoji() {
    let document = Document::with_text("a\u{301}👩‍👩‍👧‍👦Z");
    let mut at = document.first_position();
    at = document.next_grapheme(at).unwrap();
    assert_eq!(at.offset, 2);
    let after_family = document.next_grapheme(at).unwrap();
    assert_eq!(after_family.offset, 9);
    assert_eq!(document.previous_grapheme(after_family).unwrap(), at);
    assert_eq!(document.previous_grapheme(at).unwrap().offset, 0);
}

#[test]
fn save_close_reopen_twice_retains_editable_text_image_and_links() {
    let mut editor = Editor::new(Document::with_text("Первый абзац\nAl doilea paragraf")).unwrap();
    let id = add_image(&mut editor, 0, 7);
    editor.document.source_pdf = Some(Arc::new(b"%PDF-1.7 retained source".to_vec()));
    editor.document.page.width = 720.0;
    editor.document.page.height = 360.0;
    editor.document.source_pages = vec![editor.document.page.clone()];
    editor.document.paragraphs[0].page_settings = Some(editor.document.page.clone());
    editor
        .execute(Command::Format {
            range: range(&editor.document, (1, 0), (1, 2)),
            patch: StylePatch {
                link: Some(Some("https://example.test".into())),
                ..StylePatch::default()
            },
        })
        .unwrap();
    let bytes = encode_project(&editor.document).unwrap();
    let restored = decode_project(&bytes).unwrap();
    assert_eq!(restored, editor.document);
    let mut reopened = Editor::new(restored).unwrap();
    reopened
        .execute(Command::ReplaceInline {
            range: Selection::caret(position(&reopened.document, 0, 0)),
            text: "Новый ".into(),
        })
        .unwrap();
    reopened
        .execute(Command::UpdateImage {
            id,
            patch: ImagePatch {
                placement: Some(ImagePlacement::WrapLeft),
                ..ImagePatch::default()
            },
        })
        .unwrap();
    let again = decode_project(&encode_project(&reopened.document).unwrap()).unwrap();
    assert_eq!(
        again.text(),
        "Новый Первый \u{fffc}абзац\nAl doilea paragraf"
    );
    assert_eq!(again.image(id).unwrap().placement, ImagePlacement::WrapLeft);
    assert_eq!(again.page.width, 720.0);
    assert_eq!(again.page.height, 360.0);
    assert_eq!(
        again.source_pdf.unwrap().as_slice(),
        b"%PDF-1.7 retained source"
    );
}

#[test]
fn project_binary_payloads_are_not_json_arrays_and_invalid_versions_are_rejected() {
    let mut editor = Editor::default();
    add_image(&mut editor, 0, 0);
    let bytes = encode_project(&editor.document).unwrap();
    let mut archive = zip::ZipArchive::new(Cursor::new(bytes)).unwrap();
    let mut manifest = String::new();
    archive
        .by_name("manifest.json")
        .unwrap()
        .read_to_string(&mut manifest)
        .unwrap();
    assert!(!manifest.contains("\"bytes\""));
    let mut json: serde_json::Value = serde_json::from_str(&manifest).unwrap();
    json["version"] = serde_json::json!(999);
    let mut archive = zip::ZipWriter::new(Cursor::new(Vec::new()));
    archive
        .start_file("manifest.json", zip::write::SimpleFileOptions::default())
        .unwrap();
    archive
        .write_all(&serde_json::to_vec(&json).unwrap())
        .unwrap();
    let unsupported = archive.finish().unwrap().into_inner();
    assert!(matches!(
        decode_project(&unsupported),
        Err(CoreError::UnsupportedVersion(999))
    ));
    assert!(decode_project(b"not a ZIP file").is_err());
}

#[test]
fn validation_failure_leaves_existing_saved_file_unchanged() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("document.n1pdf");
    let mut document = Document::with_text("Saved draft");
    save_project(&document, &path).unwrap();
    let before = std::fs::read(&path).unwrap();
    document.page.width = f32::NAN;
    assert!(save_project(&document, &path).is_err());
    assert_eq!(std::fs::read(&path).unwrap(), before);
    assert_eq!(load_project(&path).unwrap().text(), "Saved draft");
}

#[test]
fn local_profiles_themes_and_languages_survive_restart() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("config").join("settings.json");
    let settings = Settings {
        theme: Theme::Dark,
        ui_language: "ro".into(),
        profiles: BTreeMap::from([(
            "study".into(),
            Profile {
                name: "Учёба / Studii".into(),
                ocr_languages: vec!["eng".into(), "rus".into(), "ron".into()],
                ocr_mode: "always".into(),
                ..Profile::default()
            },
        )]),
        active_profile: "study".into(),
        ..Settings::default()
    };
    settings.save(&path).unwrap();
    assert_eq!(Settings::load(&path).unwrap(), settings);
    std::fs::write(&path, b"{broken settings").unwrap();
    assert!(Settings::load(&path).is_err());
    assert_eq!(std::fs::read(&path).unwrap(), b"{broken settings");
}

#[test]
fn older_profiles_and_import_reports_receive_additive_defaults() {
    let mut previous_profile = serde_json::to_value(Profile::default()).unwrap();
    previous_profile.as_object_mut().unwrap().remove("ocr_mode");
    let profile: Profile = serde_json::from_value(previous_profile).unwrap();
    assert_eq!(profile.ocr_mode, "auto");
    let report: PageImportReport =
        serde_json::from_str("{\"page_index\":0,\"native_chars\":12}").unwrap();
    assert_eq!(report.preserved_glyphs, 0);
    let mut settings = Settings::default();
    settings.profile_mut().ocr_mode = "unknown".into();
    assert!(settings.validate().is_err());
}

#[test]
fn legacy_recent_list_migrates_without_changing_its_file() {
    let dir = tempfile::tempdir().unwrap();
    let json = br#"["b.pdf","a.pdf","b.pdf"]"#;
    std::fs::write(dir.path().join("recent.json"), json).unwrap();
    let path = dir.path().join("settings.json");
    let settings = n1ce_core::Settings::load(&path).unwrap();
    assert_eq!(
        settings.recent_files,
        vec![std::path::PathBuf::from("b.pdf"), "a.pdf".into()]
    );
    settings.save(&path).unwrap();
    assert_eq!(std::fs::read(dir.path().join("recent.json")).unwrap(), json);
    assert_eq!(n1ce_core::Settings::load(path).unwrap(), settings);
}

#[test]
fn inserting_and_deleting_across_spans_keeps_logical_cells_and_undo() {
    use n1ce_core::{TableAxis, TableEdit};
    let mut editor = n1ce_core::Editor::default();
    let at = editor.selection.focus;
    editor
        .transact("table", |d| d.insert_table(at, 3, 3))
        .unwrap();
    let cells = editor.document.tables[0].cells.clone();
    editor
        .transact("vertical span", |d| {
            d.merge_table_cells(cells[0].paragraph, cells[3].paragraph)
        })
        .unwrap();
    let original = editor.document.clone();
    editor
        .transact("insert row", |d| {
            d.edit_table_axis(cells[1].paragraph, TableAxis::Row, TableEdit::InsertAfter)
        })
        .unwrap();
    assert_eq!(editor.document.tables[0].cells[0].row_span, 3);
    assert_eq!(editor.document.tables[0].rows, 4);
    editor
        .transact("delete column", |d| {
            d.edit_table_axis(cells[1].paragraph, TableAxis::Column, TableEdit::Delete)
        })
        .unwrap();
    assert_eq!(editor.document.tables[0].columns.len(), 2);
    assert!(editor.undo() && editor.undo());
    assert_eq!(editor.document, original);
}
