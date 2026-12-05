use crate::model::{EditorModel, core_selection, rich_selection};
use crate::settings::Settings;
use anyhow::{Context, Result};
use eframe::egui::{self, Align, Color32, Id, Key, Layout, Modifiers, RichText};
use egui_richedit::{Mark, RichEdit, Value};
use image::ImageDecoder;
use n1ce_core::{
    Alignment, Command, Document, Editor, ImageAsset, ImageRef, Selection, StylePatch,
};
use n1ce_layout::{LayoutPlan, install_fonts, layout_document};
use std::{
    collections::HashMap,
    io::Cursor,
    path::PathBuf,
    sync::{Arc, mpsc},
    time::Duration,
};

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Tab {
    Home,
    Insert,
    Layout,
    Pages,
    View,
}

#[derive(Clone)]
pub(crate) enum PendingAction {
    New,
    OpenDialog,
    FileMenu,
    OpenResult(PathBuf),
    Quit,
}

pub(crate) enum WorkerResult {
    Opened {
        document: Box<Document>,
        source_info: std::result::Result<n1ce_pdf::SourceInfo, String>,
        path: PathBuf,
        project: bool,
    },
    Exported(PathBuf),
    PhysicalCopy(PathBuf),
    PageFields(usize, n1ce_pdf::PageFields),
    SourceRendered {
        page: usize,
        image: n1ce_pdf::RenderedPage,
    },
    Failed(String),
}

pub struct N1ceApp {
    pub editor: Editor,
    pub(crate) navigation: crate::navigation::Navigation,
    pub(crate) managed: bool,
    pub(crate) workspace_action: Option<PendingAction>,
    pub(crate) rich: RichEdit<u64>,
    pub(crate) settings: Settings,
    pub(crate) tab: Tab,
    pub(crate) plan: Option<LayoutPlan>,
    pub(crate) layout_dirty: bool,
    pub(crate) textures: HashMap<String, (Arc<ImageAsset>, egui::TextureHandle)>,
    pub(crate) project_path: Option<PathBuf>,
    pub(crate) input_path: Option<PathBuf>,
    pub(crate) source_info: n1ce_pdf::SourceInfo,
    pub(crate) selected_image: Option<u64>,
    pub(crate) image_edit_group: Option<u64>,
    pub(crate) preserve_aspect: bool,
    pub(crate) pending: Option<PendingAction>,
    pub(crate) allow_close: bool,
    pub(crate) close_after_worker: bool,
    pub(crate) worker: Option<mpsc::Receiver<WorkerResult>>,
    pub(crate) busy: String,
    pub(crate) status: String,
    pub(crate) error: Option<String>,
    pub(crate) fields: Option<(usize, n1ce_pdf::PageFields)>,
    pub(crate) settings_open: bool,
    pub(crate) import_report_open: bool,
    pub(crate) page_settings_open: bool,
    pub(crate) export_warning_open: bool,
    pub(crate) page_draft: n1ce_core::PageSettings,
    pub(crate) new_profile_name: String,
    pub(crate) ocr_mode: n1ce_pdf::OcrMode,
    pub(crate) source_view: bool,
    pub(crate) review_on_edit: bool,
    pub(crate) source_page: usize,
    pub(crate) source_mode: u8,
    pub(crate) source_scale: f32,
    pub(crate) source_fit: u8,
    pub(crate) source_cache: std::collections::VecDeque<(usize, egui::TextureHandle)>,
    pub(crate) source_texture: Option<egui::TextureHandle>,
    pub(crate) ocr_language_input: String,
    pub(crate) editing_profile: String,
}

impl N1ceApp {
    pub fn new(ctx: &egui::Context, initial: Option<PathBuf>) -> Self {
        install_fonts(ctx);
        let (settings, error) = Settings::load();
        settings.apply_theme(ctx);
        ctx.set_zoom_factor(settings.zoom);
        Self::from_settings(settings, error, initial)
    }

    pub(crate) fn from_settings(
        settings: Settings,
        error: Option<String>,
        initial: Option<PathBuf>,
    ) -> Self {
        let mut editor = Editor::default();
        editor.document.title = "Без названия".into();
        let ocr_mode = settings.ocr_mode();
        let mut rich = RichEdit::new(Id::unique("n1cepdf-document"));
        rich.select(rich_selection(editor.selection));
        let mut app = Self {
            editor,
            managed: false,
            navigation: Default::default(),
            workspace_action: None,
            rich,
            settings,
            tab: Tab::Home,
            plan: None,
            layout_dirty: true,
            textures: HashMap::new(),
            project_path: None,
            input_path: None,
            source_info: Default::default(),
            selected_image: None,
            image_edit_group: None,
            preserve_aspect: true,
            pending: None,
            allow_close: false,
            close_after_worker: false,
            worker: None,
            busy: String::new(),
            status: "Новый документ. Введите текст или откройте PDF.".into(),
            error,
            fields: None,
            settings_open: false,
            import_report_open: false,
            page_settings_open: false,
            export_warning_open: false,
            page_draft: Default::default(),
            new_profile_name: String::new(),
            ocr_mode,
            source_view: false,
            review_on_edit: false,
            source_page: 0,
            source_mode: 1,
            source_scale: 1.0,
            source_fit: 1,
            source_cache: Default::default(),
            source_texture: None,
            ocr_language_input: String::new(),
            editing_profile: String::new(),
        };
        if let Some(path) = initial {
            app.start_open(path);
        }
        app
    }

    /// Kept separate from eframe to permit real egui input/painting in headless tests.
    pub fn show(&mut self, ui: &mut egui::Ui) {
        let ctx = ui.ctx().clone();
        self.poll_worker(&ctx);
        if self.close_after_worker && self.worker.is_none() {
            self.close_after_worker = false;
            if self.error.is_none() {
                self.request(PendingAction::Quit, &ctx);
            }
        }
        if !self.managed && ctx.input(|i| i.viewport().close_requested()) && !self.allow_close {
            if self.worker.is_some() || self.editor.is_dirty() {
                ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
                self.request(PendingAction::Quit, &ctx);
            } else {
                self.allow_close = true;
            }
        }
        if self.can_interact() {
            self.shortcuts(&ctx);
        }
        ctx.send_viewport_cmd(egui::ViewportCommand::Title(format!(
            "{}{} — N1cePDF 2.0",
            if self.editor.is_dirty() { "● " } else { "" },
            self.editor.document.title
        )));

        egui::Panel::top("commands").show(ui, |ui| {
            ui.add_enabled_ui(self.can_interact(), |ui| self.toolbar(ui));
        });
        egui::Panel::bottom("status").show(ui, |ui| self.status_bar(ui));
        if self.navigation.open {
            egui::Panel::left("navigation")
                .default_size(245.)
                .show(ui, |ui| {
                    ui.add_enabled_ui(self.can_interact(), |ui| self.navigation(ui));
                });
        }
        if self.selected_image.is_some() && !self.source_view {
            egui::Panel::right("image-settings")
                .default_size(255.0)
                .min_size(230.0)
                .show(ui, |ui| {
                    ui.add_enabled_ui(self.can_interact() && !self.source_view, |ui| {
                        self.image_panel(ui)
                    });
                });
        }
        egui::CentralPanel::default()
            .frame(egui::Frame::new().fill(if ui.visuals().dark_mode {
                Color32::from_rgb(30, 33, 39)
            } else {
                Color32::from_rgb(232, 235, 240)
            }))
            .show(ui, |ui| {
                ui.add_enabled_ui(self.can_interact(), |ui| {
                    if self.source_view {
                        self.source_canvas(ui);
                    } else {
                        self.document_canvas(ui);
                    }
                });
            });
        self.dialogs(&ctx);
        self.fields_dialog(&ctx);
        if self.worker.is_some() {
            ctx.request_repaint_after(Duration::from_millis(70));
        }
    }

    pub(crate) fn can_interact(&self) -> bool {
        self.pending.is_none()
            && self.workspace_action.is_none()
            && self.worker.is_none()
            && !self.allow_close
            && !self.close_after_worker
            && self.fields.is_none()
            && !self.settings_open
            && !self.page_settings_open
            && !self.import_report_open
            && !self.export_warning_open
            && self.error.is_none()
    }

    pub(crate) fn enter_editing(&mut self) {
        self.source_view = false;
        self.import_report_open |= std::mem::take(&mut self.review_on_edit);
        self.tab = Tab::Home;
    }

    fn toolbar(&mut self, ui: &mut egui::Ui) {
        egui::MenuBar::new().ui(ui, |ui| {
            ui.label(RichText::new("N1cePDF").strong().size(18.0));
            ui.separator();
            if ui.button("Файл").clicked() {
                self.workspace_action = Some(PendingAction::FileMenu);
            }
            for (tab, label) in [
                (Tab::Home, "Главная"),
                (Tab::Insert, "Вставка"),
                (Tab::Layout, "Макет"),
                (Tab::Pages, "Страницы"),
                (Tab::View, "Вид"),
            ] {
                if ui.selectable_label(self.tab == tab, label).clicked() {
                    self.tab = tab;
                }
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if ui.button("Настройки").clicked() {
                    self.settings_open = true;
                }
                ui.label(RichText::new(env!("CARGO_PKG_VERSION")).small().weak());
            });
        });
        ui.separator();
        ui.add_enabled_ui(
            !self.source_view || matches!(self.tab, Tab::View | Tab::Pages),
            |ui| {
                ui.horizontal_wrapped(|ui| match self.tab {
                    Tab::Home => self.home_toolbar(ui),
                    Tab::Insert => {
                        ui.menu_button("Таблица", |ui| {
                            for (rows, cols) in [(2, 2), (3, 3), (4, 3), (5, 4)] {
                                if ui.button(format!("{rows} × {cols}")).clicked() {
                                    self.sync_selection();
                                    let at = self.editor.selection.focus;
                                    let result = self
                                        .editor
                                        .transact("Вставить таблицу", |doc| {
                                            doc.insert_table(at, rows, cols)
                                        });
                                    self.finish_table_change(result);
                                    ui.close();
                                }
                            }
                            let id = self.editor.selection.focus.paragraph;
                            if self.editor.document.table_for(id).is_some() {
                                use n1ce_core::{TableAxis, TableEdit};
                                for (label, axis, edit) in [
                                    (
                                        "Вставить строку ниже",
                                        TableAxis::Row,
                                        TableEdit::InsertAfter,
                                    ),
                                    (
                                        "Вставить столбец справа",
                                        TableAxis::Column,
                                        TableEdit::InsertAfter,
                                    ),
                                    ("Удалить строку", TableAxis::Row, TableEdit::Delete),
                                    ("Удалить столбец", TableAxis::Column, TableEdit::Delete),
                                ] {
                                    if ui.button(label).clicked() {
                                        let result = self.editor.transact(label, |doc| {
                                            doc.edit_table_axis(id, axis, edit)
                                        });
                                        self.finish_table_change(result);
                                        ui.close();
                                    }
                                }
                            }
                            if ui.button("Разделить объединённую ячейку").clicked()
                            {
                                self.sync_selection();
                                let id = self.editor.selection.focus.paragraph;
                                let result =
                                    self.editor.transact("Разделить ячейку", |doc| {
                                        doc.split_table_cell(id)
                                    });
                                self.finish_table_change(result);
                                ui.close();
                            }
                            if ui.button("Объединить выбранные ячейки").clicked()
                            {
                                self.sync_selection();
                                let selection = self.editor.selection;
                                let result = self.editor.transact(
                                    "Объединить ячейки",
                                    |doc| {
                                        doc.merge_table_cells(
                                            selection.anchor.paragraph,
                                            selection.focus.paragraph,
                                        )
                                    },
                                );
                                self.finish_table_change(result);
                                ui.close();
                            }
                        });
                        if ui.button("Изображение из файла").clicked() {
                            self.insert_image_dialog();
                        }
                        if ui
                            .button("Изображение из буфера")
                            .on_hover_text("Ctrl+Shift+V")
                            .clicked()
                        {
                            self.paste_image();
                        }
                        ui.separator();
                        if ui.button("Разрыв страницы").clicked() {
                            self.insert_page_break();
                        }
                        ui.label(
                            RichText::new("Изображение вставляется в позицию курсора")
                                .small()
                                .weak(),
                        );
                    }
                    Tab::Layout => {
                        if ui.button("Размер страницы и поля").clicked() {
                            self.page_draft = self.editor.document.page.clone();
                            self.page_settings_open = true;
                        }
                        let selected = self
                            .editor
                            .document
                            .paragraph(self.editor.selection.focus.paragraph)
                            .map(|p| p.style.line_height)
                            .unwrap_or(1.25);
                        let mut height = selected;
                        ui.label("Интервал");
                        if ui
                            .add(
                                egui::DragValue::new(&mut height)
                                    .range(0.8..=4.0)
                                    .speed(0.05),
                            )
                            .changed()
                        {
                            self.set_line_height(height);
                        }
                        ui.separator();
                        if ui.button("Отчёт об импорте").clicked() {
                            self.import_report_open = true;
                        }
                    }
                    Tab::Pages => self.physical_pages_toolbar(ui),
                    Tab::View => {
                        ui.toggle_value(&mut self.navigation.open, "Навигация");
                        if ui
                            .selectable_label(!self.source_view, "Редактирование")
                            .clicked()
                        {
                            self.enter_editing();
                        }
                        if ui
                            .add_enabled(
                                self.editor.document.source_pdf.is_some(),
                                egui::Button::new("Исходный PDF").selected(self.source_view),
                            )
                            .clicked()
                        {
                            self.source_view = true;
                            if self.source_texture.is_none() {
                                self.render_source();
                            }
                        }
                        ui.separator();
                        ui.checkbox(&mut self.settings.show_pages, "Границы страниц");
                        ui.label("Масштаб");
                        let mut zoom = self.settings.zoom * 100.0;
                        if ui
                            .add(
                                egui::Slider::new(&mut zoom, 60.0..=200.0)
                                    .suffix("%")
                                    .step_by(10.0),
                            )
                            .changed()
                        {
                            self.settings.zoom = zoom / 100.0;
                            ui.ctx().set_zoom_factor(self.settings.zoom);
                        }
                        if ui.button("100%").clicked() {
                            self.settings.zoom = 1.0;
                            ui.ctx().set_zoom_factor(1.0);
                        }
                        if ui.button("Отчёт об импорте").clicked() {
                            self.import_report_open = true;
                        }
                    }
                })
            },
        );
        ui.add_space(3.0);
    }

    fn home_toolbar(&mut self, ui: &mut egui::Ui) {
        if ui
            .add_enabled(self.editor.can_undo(), egui::Button::new("↶"))
            .on_hover_text("Отменить · Ctrl+Z")
            .clicked()
        {
            self.undo();
        }
        if ui
            .add_enabled(self.editor.can_redo(), egui::Button::new("↷"))
            .on_hover_text("Повторить · Ctrl+Y")
            .clicked()
        {
            self.redo();
        }
        ui.separator();
        self.sync_selection();
        let current = if self.editor.selection.is_caret() {
            self.editor.typing_style.clone()
        } else {
            self.editor.document.style_at(self.editor.selection.focus)
        };
        use egui_richedit::{Model, Property};
        let selection = rich_selection(self.editor.selection);
        let model = EditorModel {
            editor: &mut self.editor,
            error: &mut self.error,
        };
        let mixed_family = model
            .value(&selection.anchor, &selection.focus, Property::Family)
            .is_none();
        let mixed_size = model
            .value(&selection.anchor, &selection.focus, Property::Size)
            .is_none();
        let mut family = if mixed_family {
            String::new()
        } else {
            current.font_family.clone()
        };
        let before = family.clone();
        egui::ComboBox::from_id_salt("font-family")
            .selected_text(if mixed_family {
                "Разные"
            } else {
                &family
            })
            .width(155.0)
            .show_ui(ui, |ui| {
                for name in n1ce_layout::font_families() {
                    ui.selectable_value(&mut family, name.to_owned(), name);
                }
            });
        if family != before {
            let mut model = EditorModel {
                editor: &mut self.editor,
                error: &mut self.error,
            };
            self.layout_dirty |= self.rich.set(&mut model, Value::Family(family));
        }
        let mut size = if mixed_size { 0. } else { current.size };
        egui::ComboBox::from_id_salt("font-size")
            .selected_text(if mixed_size {
                "Разные".into()
            } else {
                format!("{} pt", size)
            })
            .width(68.0)
            .show_ui(ui, |ui| {
                for option in [
                    8.0, 9.0, 10.0, 11.0, 12.0, 14.0, 16.0, 18.0, 20.0, 24.0, 28.0, 32.0, 36.0,
                    48.0, 72.0, 96.0,
                ] {
                    ui.selectable_value(&mut size, option, format!("{option}"));
                }
            });
        if size > 0. && (mixed_size || size != current.size) {
            let mut model = EditorModel {
                editor: &mut self.editor,
                error: &mut self.error,
            };
            self.layout_dirty |= self
                .rich
                .set(&mut model, Value::Size((size * 20.0).round() as u32));
        }
        ui.separator();
        for (mark, label, hint) in [
            (Mark::Bold, "Ж", "Полужирный · Ctrl+B"),
            (Mark::Italic, "К", "Курсив · Ctrl+I"),
            (Mark::Underline, "Ч", "Подчёркнутый · Ctrl+U"),
            (Mark::Strike, "З", "Зачёркнутый"),
        ] {
            let mut model = EditorModel {
                editor: &mut self.editor,
                error: &mut self.error,
            };
            let checked = self.rich.marked(&model, mark).unwrap_or(false);
            if ui
                .selectable_label(checked, RichText::new(label).strong())
                .on_hover_text(hint)
                .clicked()
            {
                self.layout_dirty |= self.rich.toggle(&mut model, mark);
            }
        }
        let mut color = Color32::from_rgba_unmultiplied(
            current.color[0],
            current.color[1],
            current.color[2],
            current.color[3],
        );
        if ui
            .color_edit_button_srgba(&mut color)
            .on_hover_text("Цвет текста")
            .changed()
        {
            self.command(Command::Format {
                range: self.editor.selection,
                patch: StylePatch {
                    color: Some(color.to_array()),
                    ..Default::default()
                },
            });
        }
        ui.separator();
        let alignment = self
            .editor
            .document
            .paragraph(self.editor.selection.focus.paragraph)
            .map(|p| p.style.alignment)
            .unwrap_or_default();
        for (value, label) in [
            (Alignment::Left, "Слева"),
            (Alignment::Center, "По центру"),
            (Alignment::Right, "Справа"),
            (Alignment::Justified, "По ширине"),
        ] {
            if ui.selectable_label(alignment == value, label).clicked() {
                self.set_alignment(value);
            }
        }
    }

    fn status_bar(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            if self.worker.is_some() {
                ui.spinner();
                ui.label(&self.busy);
                if self.close_after_worker {
                    ui.label("Окно закроется после завершения операции.");
                }
            } else {
                ui.label(RichText::new(&self.status).small());
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                let pages = if self.source_view {
                    self.editor.document.source_pages.len()
                } else {
                    self.plan.as_ref().map_or(0, |p| p.pages.len())
                };
                let characters: usize = self
                    .editor
                    .document
                    .paragraphs
                    .iter()
                    .map(|p| p.char_len())
                    .sum();
                ui.label(format!("Страниц: {pages}  ·  Символов: {characters}"));
                if self.editor.document.import_report.needs_review()
                    && ui.small_button("Проверить импорт").clicked()
                {
                    self.import_report_open = true;
                }
            });
        });
    }

    fn shortcuts(&mut self, ctx: &egui::Context) {
        let key = |m, k| ctx.input_mut(|i| i.consume_key(m, k));
        if key(Modifiers::COMMAND, Key::F) {
            self.find_panel();
        }
        if key(Modifiers::NONE, Key::F9) {
            self.navigation.open = !self.navigation.open;
        }
        if key(Modifiers::COMMAND, Key::N) {
            self.request(PendingAction::New, ctx);
            if !self.can_interact() {
                return;
            }
        }
        if key(Modifiers::COMMAND, Key::O) {
            self.request(PendingAction::OpenDialog, ctx);
            if !self.can_interact() {
                return;
            }
        }
        if key(Modifiers::COMMAND | Modifiers::SHIFT, Key::S) {
            self.save_project(true);
        } else if key(Modifiers::COMMAND, Key::S) {
            self.save_project(false);
        }
        if !self.can_interact() {
            return;
        }
        if key(Modifiers::COMMAND, Key::E) {
            self.export_pdf(ctx);
            if !self.can_interact() {
                return;
            }
        }
        if self.source_view {
            return;
        }
        if self.rich.has_focus(ctx) {
            let images = ctx.input_mut(|input| {
                let mut images = Vec::new();
                input.events.retain(|event| {
                    if let egui::Event::PasteImage(image) = event {
                        images.push(image.clone());
                        false
                    } else {
                        true
                    }
                });
                images
            });
            for image in images {
                let pixels: Vec<u8> = image
                    .pixels
                    .iter()
                    .flat_map(|pixel| pixel.to_srgba_unmultiplied())
                    .collect();
                let result =
                    image::RgbaImage::from_raw(image.width() as u32, image.height() as u32, pixels)
                        .context("Некорректное изображение в буфере")
                        .and_then(|image| {
                            let mut bytes = Cursor::new(Vec::new());
                            image::DynamicImage::ImageRgba8(image)
                                .write_to(&mut bytes, image::ImageFormat::Png)?;
                            self.insert_image_bytes(
                                bytes.into_inner(),
                                "Изображение из буфера.png".into(),
                            )
                        });
                if let Err(error) = result {
                    self.error = Some(format!("Изображение не вставлено: {error:#}"));
                    return;
                }
            }
        }
        if key(Modifiers::COMMAND | Modifiers::SHIFT, Key::Z) || key(Modifiers::COMMAND, Key::Y) {
            self.redo();
        } else if key(Modifiers::COMMAND, Key::Z) {
            self.undo();
        }
        if key(Modifiers::COMMAND | Modifiers::SHIFT, Key::V) {
            self.paste_image();
        }
        if self.selected_image.is_some()
            && self.rich.has_focus(ctx)
            && key(Modifiers::NONE, Key::Delete)
        {
            let id = self.selected_image.take().unwrap();
            self.command(Command::DeleteImage { id });
        }
    }

    pub(crate) fn sync_selection(&mut self) {
        if let Some(selection) = self.rich.selection() {
            let selection = core_selection(selection);
            if self.editor.selection != selection {
                let _ = self.editor.set_selection(selection);
            }
        }
    }

    pub(crate) fn command(&mut self, command: Command) -> bool {
        match self.editor.execute(command) {
            Ok(_) => {
                self.changed();
                true
            }
            Err(error) => {
                self.error = Some(format!("Изменение не выполнено: {error}"));
                false
            }
        }
    }

    pub(crate) fn changed(&mut self) {
        self.layout_dirty = true;
        self.rich.document_replaced();
        self.status = "Есть несохранённые изменения".into();
    }

    pub(crate) fn undo(&mut self) {
        if self.editor.undo() {
            self.selected_image = None;
            self.changed();
            self.rich.select(rich_selection(self.editor.selection));
            self.status = "Действие отменено".into();
        }
    }
    pub(crate) fn redo(&mut self) {
        if self.editor.redo() {
            self.selected_image = None;
            self.changed();
            self.rich.select(rich_selection(self.editor.selection));
            self.status = "Действие повторено".into();
        }
    }

    pub(crate) fn request(&mut self, action: PendingAction, ctx: &egui::Context) {
        if self.managed {
            self.workspace_action = Some(action);
            return;
        }
        if matches!(action, PendingAction::Quit) && self.worker.is_some() {
            self.close_after_worker = true;
            return;
        }
        if self.editor.is_dirty() {
            self.pending = Some(action);
        } else {
            self.perform(action, ctx);
        }
    }

    pub(crate) fn perform(&mut self, action: PendingAction, ctx: &egui::Context) {
        match action {
            PendingAction::OpenResult(path) => self.start_open(path),
            PendingAction::FileMenu => self.workspace_action = Some(PendingAction::FileMenu),
            PendingAction::New => {
                let document = Document {
                    title: "Без названия".into(),
                    ..Default::default()
                };
                self.replace_document(document, None);
            }
            PendingAction::OpenDialog => {
                if let Some(path) = rfd::FileDialog::new()
                    .add_filter("PDF и проекты N1cePDF", &["pdf", "n1pdf"])
                    .pick_file()
                {
                    self.start_open(path);
                }
            }
            PendingAction::Quit => {
                if self.worker.is_some() {
                    self.close_after_worker = true;
                    return;
                }
                self.allow_close = true;
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        }
    }

    pub(crate) fn replace_document(&mut self, document: Document, path: Option<PathBuf>) {
        match Editor::new(document) {
            Ok(editor) => {
                self.editor = editor;
                self.project_path = path;
                self.textures.clear();
                self.fields = None;
                self.selected_image = None;
                self.source_view = false;
                self.source_page = 0;
                self.source_cache.clear();
                self.source_texture = None;
                self.layout_dirty = true;
                self.plan = None;
                self.rich.document_replaced();
                self.rich.select(rich_selection(self.editor.selection));
                self.import_report_open = self.editor.document.import_report.needs_review();
                self.export_warning_open = false;
                self.status = if self.import_report_open {
                    "Документ открыт. Проверьте отчёт об импорте."
                } else {
                    "Документ открыт"
                }
                .into();
            }
            Err(error) => self.error = Some(format!("Документ не открыт: {error}")),
        }
    }

    pub(crate) fn start_open(&mut self, path: PathBuf) {
        if self.worker.is_some() {
            return;
        }
        let options = n1ce_pdf::ImportOptions {
            ocr: self.ocr_mode,
            languages: self.settings.languages(),
            ..Default::default()
        };
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        self.busy = format!(
            "Открытие {}…",
            path.file_name().unwrap_or_default().to_string_lossy()
        );
        std::thread::spawn(move || {
            let project = path
                .extension()
                .is_some_and(|e| e.eq_ignore_ascii_case("n1pdf"));
            let result: Result<Document> = if project {
                n1ce_core::load_project(&path).map_err(Into::into)
            } else {
                n1ce_pdf::import_pdf(&path, &options).map_err(Into::into)
            };
            let result = match result {
                Ok(document) => WorkerResult::Opened {
                    source_info: document.source_pdf.as_ref().map_or_else(
                        || Ok(Default::default()),
                        |pdf| n1ce_pdf::source_info(pdf).map_err(|e| e.to_string()),
                    ),
                    document: Box::new(document),
                    path,
                    project,
                },
                Err(error) => WorkerResult::Failed(format!("Не удалось открыть файл: {error:#}")),
            };
            let _ = tx.send(result);
        });
    }

    pub(crate) fn poll_worker(&mut self, ctx: &egui::Context) {
        let result = self.worker.as_ref().and_then(|rx| match rx.try_recv() {
            Ok(result) => Some(result),
            Err(mpsc::TryRecvError::Disconnected) => Some(WorkerResult::Failed(
                "Операция была прервана. Текущий документ сохранён в редакторе.".into(),
            )),
            Err(mpsc::TryRecvError::Empty) => None,
        });
        if let Some(result) = result {
            self.worker = None;
            self.busy.clear();
            match result {
                WorkerResult::Opened {
                    document,
                    source_info,
                    path,
                    project,
                } => {
                    self.source_info = source_info.unwrap_or_else(|e| n1ce_pdf::SourceInfo {
                        properties: vec![("PDF".into(), e)],
                        ..Default::default()
                    });
                    self.input_path = Some(path.clone());
                    self.settings.remember(path.clone());
                    let _ = self.settings.save();
                    self.replace_document(*document, project.then_some(path));
                    if self.managed && !project && self.editor.document.source_pdf.is_some() {
                        self.source_view = true;
                        self.review_on_edit = self.import_report_open;
                        self.import_report_open = false;
                        self.tab = Tab::View;
                    }
                }
                WorkerResult::PageFields(page, fields) => self.fields = Some((page, fields)),
                WorkerResult::PhysicalCopy(path) => {
                    self.workspace_action = Some(PendingAction::OpenResult(path))
                }
                WorkerResult::Exported(path) => {
                    self.status = format!("PDF экспортирован: {}", path.display())
                }
                WorkerResult::SourceRendered { page, image } => {
                    let rgba = egui::ColorImage::from_rgba_unmultiplied(
                        [image.width as usize, image.height as usize],
                        &image.rgba,
                    );
                    let texture = ctx.load_texture(
                        format!("source-page-{page}"),
                        rgba,
                        egui::TextureOptions::LINEAR,
                    );
                    self.source_cache.retain(|(p, _)| *p != page);
                    self.source_cache.push_back((page, texture.clone()));
                    if self.source_cache.len() > 12 {
                        self.source_cache.pop_front();
                    }
                    self.source_texture = Some(texture);
                    self.status = "Исходный PDF".into();
                }
                WorkerResult::Failed(error) => self.error = Some(error),
            }
            ctx.request_repaint();
        }
    }

    pub(crate) fn save_project(&mut self, save_as: bool) -> bool {
        let path = if !save_as {
            self.project_path.clone()
        } else {
            None
        };
        let path = path.or_else(|| {
            rfd::FileDialog::new()
                .add_filter("Проект N1cePDF", &["n1pdf"])
                .set_file_name(format!("{}.n1pdf", safe_name(&self.editor.document.title)))
                .save_file()
        });
        let Some(mut path) = path else {
            return false;
        };
        if path.extension().is_none() {
            path.set_extension("n1pdf");
        }
        match n1ce_core::save_project(&self.editor.document, &path) {
            Ok(()) => {
                self.editor.set_clean();
                self.project_path = Some(path.clone());
                self.settings.remember(path.clone());
                let _ = self.settings.save();
                self.status = format!("Проект сохранён: {}", path.display());
                true
            }
            Err(error) => {
                self.error = Some(format!("Проект не сохранён: {error}"));
                false
            }
        }
    }

    fn finish_table_change(&mut self, result: n1ce_core::Result<n1ce_core::Position>) {
        match result {
            Ok(position) => {
                self.editor.selection = Selection::caret(position);
                self.rich.select(rich_selection(self.editor.selection));
                self.layout_dirty = true;
                self.selected_image = None;
            }
            Err(error) => self.error = Some(error.to_string()),
        }
    }

    pub(crate) fn export_pdf(&mut self, ctx: &egui::Context) {
        if !self
            .editor
            .document
            .import_report
            .omitted_regions
            .is_empty()
        {
            self.export_warning_open = true;
            return;
        }
        self.start_export_pdf(ctx);
    }

    pub(crate) fn start_export_pdf(&mut self, ctx: &egui::Context) {
        if self.worker.is_some() {
            return;
        }
        let Some(mut path) = rfd::FileDialog::new()
            .add_filter("PDF", &["pdf"])
            .set_file_name(format!("{}.pdf", safe_name(&self.editor.document.title)))
            .save_file()
        else {
            return;
        };
        if path.extension().is_none() {
            path.set_extension("pdf");
        }
        if self.layout_dirty || self.plan.is_none() {
            self.plan = Some(layout_document(ctx, &self.editor.document));
            self.layout_dirty = false;
        }
        let document = self.editor.document.clone();
        let plan = self.plan.as_ref().unwrap().clone();
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        self.busy = "Экспорт PDF…".into();
        std::thread::spawn(move || {
            let result = match n1ce_pdf::export_pdf(&path, &document, &plan) {
                Ok(()) => WorkerResult::Exported(path),
                Err(error) => WorkerResult::Failed(format!("PDF не экспортирован: {error:#}")),
            };
            let _ = tx.send(result);
        });
    }

    pub(crate) fn insert_image_dialog(&mut self) {
        if let Some(path) = rfd::FileDialog::new()
            .add_filter(
                "Изображения",
                &["png", "jpg", "jpeg", "webp", "bmp", "tiff", "gif"],
            )
            .pick_file()
        {
            let result = std::fs::read(&path)
                .map_err(anyhow::Error::from)
                .and_then(|bytes| {
                    self.insert_image_bytes(
                        bytes,
                        path.file_name()
                            .unwrap_or_default()
                            .to_string_lossy()
                            .into_owned(),
                    )
                });
            if let Err(error) = result {
                self.error = Some(format!("Изображение не вставлено: {error:#}"));
            }
        }
    }

    pub(crate) fn paste_image(&mut self) {
        let read = || -> Result<Vec<u8>> {
            let mut clipboard = arboard::Clipboard::new().context("Буфер обмена недоступен")?;
            let data = clipboard.get_image().context(
                "В буфере нет изображения. Скопируйте само изображение или вставьте его из файла.",
            )?;
            let image = image::RgbaImage::from_raw(
                data.width as u32,
                data.height as u32,
                data.bytes.into_owned(),
            )
            .context("Некорректное изображение в буфере")?;
            let mut output = Cursor::new(Vec::new());
            image::DynamicImage::ImageRgba8(image)
                .write_to(&mut output, image::ImageFormat::Png)?;
            Ok(output.into_inner())
        };
        match read()
            .and_then(|bytes| self.insert_image_bytes(bytes, "Изображение из буфера.png".into()))
        {
            Ok(()) => {}
            Err(error) => self.error = Some(format!("{error:#}")),
        }
    }

    pub fn insert_image_bytes(&mut self, bytes: Vec<u8>, name: String) -> Result<()> {
        self.sync_selection();
        let mut reader = image::ImageReader::new(Cursor::new(&bytes)).with_guessed_format()?;
        let mut limits = image::Limits::default();
        limits.max_alloc = Some(512 * 1024 * 1024);
        reader.limits(limits);
        let mut decoder = reader
            .into_decoder()
            .context("Формат изображения не поддержан или файл повреждён")?;
        let orientation = decoder.orientation()?;
        let mut decoded = image::DynamicImage::from_decoder(decoder)?;
        decoded.apply_orientation(orientation);
        let pixels = (decoded.width(), decoded.height());
        anyhow::ensure!(pixels.0 > 0 && pixels.1 > 0, "Пустое изображение");
        // Store a normalized PNG once. This also makes project reload and PDF export independent of file paths.
        let mut normalized = Cursor::new(Vec::new());
        decoded.write_to(&mut normalized, image::ImageFormat::Png)?;
        let width = (pixels.0 as f32 * 0.75)
            .min(self.editor.document.page.content_width())
            .clamp(12.0, 320.0);
        let height = width * pixels.1 as f32 / pixels.0 as f32;
        let range = self.editor.selection;
        let asset = ImageAsset {
            name,
            mime_type: "image/png".into(),
            bytes: normalized.into_inner(),
            pixel_width: pixels.0,
            pixel_height: pixels.1,
        };
        let position =
            self.editor.transact("Вставить изображение", |document| {
                let at = if range.is_caret() {
                    range.focus
                } else {
                    document.replace_inline(range, "", None)?
                };
                let asset_id = format!("image-{}", document.alloc_id());
                document.assets.insert(asset_id.clone(), Arc::new(asset));
                document.insert_image(
                    at,
                    ImageRef {
                        asset_id,
                        width,
                        height,
                        ..Default::default()
                    },
                )
            })?;
        self.editor.selection = Selection::caret(position);
        self.selected_image = self
            .editor
            .document
            .paragraph(position.paragraph)
            .and_then(|p| {
                let mut offset = 0;
                p.runs.iter().find_map(|run| {
                    let current = offset;
                    offset += run.char_len();
                    match run {
                        n1ce_core::Inline::Image(image) if current + 1 == position.offset => {
                            Some(image.id)
                        }
                        _ => None,
                    }
                })
            });
        self.changed();
        self.status = "Изображение вставлено. Размер и обтекание — в панели справа.".into();
        self.rich.select(rich_selection(self.editor.selection));
        Ok(())
    }

    fn selected_paragraphs(&self) -> Vec<u64> {
        let doc = &self.editor.document;
        let Ok((start, end)) = doc.ordered_selection(self.editor.selection) else {
            return vec![];
        };
        let a = doc
            .paragraphs
            .iter()
            .position(|p| p.id == start.paragraph)
            .unwrap_or(0);
        let b = doc
            .paragraphs
            .iter()
            .position(|p| p.id == end.paragraph)
            .unwrap_or(a);
        doc.paragraphs[a..=b].iter().map(|p| p.id).collect()
    }

    fn set_alignment(&mut self, alignment: Alignment) {
        self.sync_selection();
        let ids = self.selected_paragraphs();
        let result = self.editor.transact("Выравнивание абзаца", |document| {
            for id in ids {
                if let Some(p) = document.paragraph_mut(id) {
                    p.style.alignment = alignment;
                }
            }
            Ok(())
        });
        if let Err(error) = result {
            self.error = Some(error.to_string());
        } else {
            self.changed();
        }
    }

    fn set_line_height(&mut self, height: f32) {
        self.sync_selection();
        let ids = self.selected_paragraphs();
        let result = self.editor.transact("Межстрочный интервал", |document| {
            for id in ids {
                if let Some(p) = document.paragraph_mut(id) {
                    p.style.line_height = height;
                }
            }
            Ok(())
        });
        if let Err(error) = result {
            self.error = Some(error.to_string());
        } else {
            self.changed();
        }
    }

    fn insert_page_break(&mut self) {
        self.sync_selection();
        if self.command(Command::Split {
            at: self.editor.selection.focus,
        }) {
            let id = self.editor.selection.focus.paragraph;
            if let Some(paragraph) = self.editor.document.paragraph(id) {
                let mut style = paragraph.style.clone();
                style.page_break_before = true;
                if let Err(error) = self.editor.execute_grouped(
                    Command::SetParagraphStyle {
                        paragraphs: vec![id],
                        style,
                    },
                    false,
                ) {
                    self.error = Some(error.to_string());
                } else {
                    self.changed();
                }
                self.rich.select(rich_selection(self.editor.selection));
            }
        }
    }

    pub(crate) fn render_source(&mut self) {
        if self.worker.is_some() {
            return;
        }
        let Some(bytes) = self.editor.document.source_pdf.clone() else {
            return;
        };
        self.render_source_at(self.source_page, bytes);
    }

    pub(crate) fn render_source_at(&mut self, page: usize, bytes: Arc<Vec<u8>>) {
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        self.busy = format!("Исходная страница {}…", page + 1);
        std::thread::spawn(move || {
            let result = match n1ce_pdf::render_source_page(bytes.as_slice(), page, 1400) {
                Ok(image) => WorkerResult::SourceRendered { page, image },
                Err(error) => {
                    WorkerResult::Failed(format!("Не удалось показать исходный PDF: {error:#}"))
                }
            };
            let _ = tx.send(result);
        });
    }
}

fn safe_name(title: &str) -> String {
    let name: String = title
        .chars()
        .map(|c| {
            if "<>:\"/\\|?*".contains(c) || c.is_control() {
                '_'
            } else {
                c
            }
        })
        .collect();
    let name = name.trim().trim_end_matches('.');
    if name.is_empty() || name == "Untitled" {
        "Документ".into()
    } else {
        name.into()
    }
}

impl eframe::App for N1ceApp {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        self.show(ui);
    }
    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        let _ = self.settings.save();
    }
}
