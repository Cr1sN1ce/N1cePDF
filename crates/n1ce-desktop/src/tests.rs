use crate::{
    N1ceApp,
    model::{EditorModel, rich_selection},
    smoke::{frame, test_image},
};
use eframe::egui::{self, Event};
use egui_richedit::{Edit, Mark, Model, Position as RichPosition};
use n1ce_core::{Command, Document, ImagePatch, ImagePlacement, Position, Selection};

#[test]
fn real_surface_replaces_selection_across_paragraphs_and_undo_restores_it() {
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    let document = Document::with_text("Первый абзац\nAl doilea paragraf\nThird paragraph");
    let original = document.text();
    app.replace_document(document, None);
    frame(&ctx, &mut app, vec![]);
    let selection = Selection {
        anchor: Position {
            paragraph: app.editor.document.paragraphs[0].id,
            offset: 7,
        },
        focus: Position {
            paragraph: app.editor.document.paragraphs[1].id,
            offset: 10,
        },
    };
    app.editor.set_selection(selection).unwrap();
    app.rich.select(rich_selection(selection));
    frame(&ctx, &mut app, vec![]);
    frame(&ctx, &mut app, vec![Event::Text("общий текст".into())]);
    assert_eq!(app.editor.document.paragraphs.len(), 2);
    assert!(app.editor.document.text().contains("общий текст"));
    assert!(app.error.is_none(), "{:?}", app.error);
    app.undo();
    assert_eq!(app.editor.document.text(), original);
    app.redo();
    assert!(app.editor.document.text().contains("общий текст"));
}

#[test]
fn editor_keeps_image_and_its_wrap_after_text_edit_and_project_reload() {
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    app.replace_document(
        Document::with_text(&"Words follow the image across the page. ".repeat(30)),
        None,
    );
    frame(&ctx, &mut app, vec![]);
    let paragraph = app.editor.document.paragraphs[0].id;
    let selection = Selection::caret(Position {
        paragraph,
        offset: 6,
    });
    app.editor.set_selection(selection).unwrap();
    app.rich.select(rich_selection(selection));
    app.insert_image_bytes(test_image().unwrap(), "image.png".into())
        .unwrap();
    let image = app.selected_image.unwrap();
    assert!(app.command(Command::UpdateImage {
        id: image,
        patch: ImagePatch {
            placement: Some(ImagePlacement::WrapLeft),
            width: Some(130.0),
            height: Some(95.0),
            ..Default::default()
        }
    }));
    let at = Selection::caret(Position {
        paragraph,
        offset: 0,
    });
    app.editor.set_selection(at).unwrap();
    app.rich.select(rich_selection(at));
    frame(&ctx, &mut app, vec![]);
    frame(
        &ctx,
        &mut app,
        vec![Event::Text("Вставлено перед изображением. ".into())],
    );
    frame(&ctx, &mut app, vec![]);
    assert_eq!(app.plan.as_ref().unwrap().images.len(), 1);
    assert_eq!(
        app.editor.document.image(image).unwrap().placement,
        ImagePlacement::WrapLeft
    );
    assert!(app.editor.document.image_position(image).unwrap().offset > 6);
    let bytes = n1ce_core::encode_project(&app.editor.document).unwrap();
    let loaded = n1ce_core::decode_project(&bytes).unwrap();
    assert_eq!(loaded, app.editor.document);
    assert!(app.error.is_none(), "{:?}", app.error);
}

#[test]
fn rich_clipboard_preserves_text_formatting() {
    let mut editor = n1ce_core::Editor::new(Document::with_text("Selected text")).unwrap();
    let id = editor.document.paragraphs[0].id;
    let mut error = None;
    let mut model = EditorModel {
        editor: &mut editor,
        error: &mut error,
    };
    let start = RichPosition::new(id, 0);
    let end = RichPosition::new(id, 8);
    model
        .apply(
            Edit::Format {
                from: start.clone(),
                to: end.clone(),
                mark: Mark::Bold,
                on: true,
            },
            true,
        )
        .unwrap();
    let fragment = model.fragment(&start, &end).unwrap();
    let at = RichPosition::new(id, 13);
    model.paste_fragment(&at, &fragment, true).unwrap();
    assert_eq!(model.editor.document.text(), "Selected textSelected");
    assert_eq!(
        model.marked(
            &RichPosition::new(id, 13),
            &RichPosition::new(id, 21),
            Mark::Bold
        ),
        Some(true)
    );
    assert!(error.is_none());
}

#[test]
fn native_clipboard_image_event_inserts_image_at_text_caret() {
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    app.replace_document(Document::with_text("Before after"), None);
    let selection = Selection::caret(Position {
        paragraph: app.editor.document.paragraphs[0].id,
        offset: 7,
    });
    app.editor.set_selection(selection).unwrap();
    app.rich.select(rich_selection(selection));
    frame(&ctx, &mut app, vec![]);
    let color = egui::ColorImage::filled([12, 8], egui::Color32::from_rgb(40, 80, 180));
    frame(
        &ctx,
        &mut app,
        vec![Event::PasteImage(std::sync::Arc::new(color))],
    );
    assert_eq!(app.editor.document.text(), "Before \u{fffc}after");
    let id = app.selected_image.unwrap();
    assert_eq!(app.editor.document.image_position(id).unwrap().offset, 7);
    assert!(app.error.is_none(), "{:?}", app.error);
    app.undo();
    assert_eq!(app.editor.document.text(), "Before after");
}

#[test]
fn native_multiline_paste_is_a_single_undo_step() {
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    app.replace_document(Document::with_text("Original"), None);
    frame(&ctx, &mut app, vec![]);
    frame(
        &ctx,
        &mut app,
        vec![Event::Paste(
            "Первая строка\nA doua linie\nThird line\n".into(),
        )],
    );
    assert_eq!(app.editor.document.paragraphs.len(), 4);
    assert!(app.editor.document.text().contains("Third line"));
    app.undo();
    assert_eq!(app.editor.document.text(), "Original");
    assert!(!app.editor.can_undo());
}

#[test]
fn opening_dirty_prompt_blocks_remaining_text_image_and_undo_events_in_same_frame() {
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    app.replace_document(Document::with_text("Keep this document"), None);
    let at = app.editor.document.last_position();
    app.command(Command::ReplaceInline {
        range: Selection::caret(at),
        text: "!".into(),
    });
    app.rich.select(rich_selection(app.editor.selection));
    frame(&ctx, &mut app, vec![]);
    let before = app.editor.document.clone();
    let key = |key| Event::Key {
        key,
        physical_key: None,
        pressed: true,
        repeat: false,
        modifiers: egui::Modifiers::COMMAND,
    };
    frame(
        &ctx,
        &mut app,
        vec![
            key(egui::Key::N),
            Event::Text("must not be inserted".into()),
            Event::PasteImage(std::sync::Arc::new(egui::ColorImage::filled(
                [8, 8],
                egui::Color32::BLUE,
            ))),
            key(egui::Key::Z),
        ],
    );
    assert!(matches!(app.pending, Some(crate::app::PendingAction::New)));
    assert_eq!(app.editor.document, before);
    assert!(app.editor.can_undo());
    assert!(app.editor.document.assets.is_empty());
}

fn close_event(ctx: &egui::Context, app: &mut N1ceApp) -> Vec<egui::ViewportCommand> {
    let mut input = egui::RawInput {
        screen_rect: Some(egui::Rect::from_min_size(
            egui::Pos2::ZERO,
            egui::vec2(1200.0, 850.0),
        )),
        ..Default::default()
    };
    input
        .viewports
        .entry(egui::ViewportId::ROOT)
        .or_default()
        .events
        .push(egui::ViewportEvent::Close);
    let mut output = ctx.run_ui(input, |ui| app.show(ui));
    let commands = output
        .viewport_output
        .get(&egui::ViewportId::ROOT)
        .unwrap()
        .commands
        .clone();
    output.textures_delta.clear();
    commands
}

#[test]
fn native_close_waits_for_worker_and_then_checks_dirty_state() {
    for dirty in [false, true] {
        let ctx = egui::Context::default();
        let mut app = N1ceApp::new(&ctx, None);
        if dirty {
            app.command(Command::ReplaceInline {
                range: app.editor.selection,
                text: "Unsaved content".into(),
            });
        }
        let (tx, rx) = std::sync::mpsc::channel();
        app.worker = Some(rx);
        app.busy = "Export test".into();
        let commands = close_event(&ctx, &mut app);
        assert!(
            commands
                .iter()
                .any(|command| matches!(command, egui::ViewportCommand::CancelClose))
        );
        assert!(
            !commands
                .iter()
                .any(|command| matches!(command, egui::ViewportCommand::Close))
        );
        assert!(app.close_after_worker);
        assert!(!app.allow_close);
        assert!(app.pending.is_none());
        tx.send(crate::app::WorkerResult::Exported("completed.pdf".into()))
            .unwrap();
        frame(&ctx, &mut app, vec![]);
        assert!(app.worker.is_none());
        assert!(!app.close_after_worker);
        if dirty {
            assert!(matches!(app.pending, Some(crate::app::PendingAction::Quit)));
            assert!(!app.allow_close);
        } else {
            assert!(app.allow_close);
        }
    }
}

#[test]
fn failed_worker_keeps_window_open_after_queued_close() {
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    let (tx, rx) = std::sync::mpsc::channel();
    app.worker = Some(rx);
    close_event(&ctx, &mut app);
    tx.send(crate::app::WorkerResult::Failed(
        "Export could not be written".into(),
    ))
    .unwrap();
    frame(&ctx, &mut app, vec![]);
    assert!(
        app.error
            .as_ref()
            .is_some_and(|error| error.contains("could not be written"))
    );
    assert!(!app.allow_close);
    assert!(!app.close_after_worker);
    assert!(app.pending.is_none());
}
