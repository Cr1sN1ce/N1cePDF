use crate::{
    app::N1ceApp,
    settings::{Profile, Theme},
};
use eframe::egui::{self, Align2, Color32, RichText};
use n1ce_pdf::{ImportOptions, OcrMode};

impl N1ceApp {
    pub(crate) fn dialogs(&mut self, ctx: &egui::Context) {
        self.dirty_dialog(ctx);
        self.settings_dialog(ctx);
        self.page_dialog(ctx);
        self.import_dialog(ctx);
        self.export_warning_dialog(ctx);
        if let Some(message) = self.error.clone() {
            let mut close = false;
            egui::Window::new("Не удалось завершить действие")
                .id(egui::Id::unique("error-dialog"))
                .collapsible(false)
                .resizable(true)
                .default_width(530.0)
                .anchor(Align2::CENTER_CENTER, [0.0, 0.0])
                .show(ctx, |ui| {
                    ui.label(&message);
                    ui.add_space(10.0);
                    ui.horizontal(|ui| {
                        if ui.button("Закрыть").clicked() {
                            close = true;
                        }
                        if ui.button("Скопировать сообщение").clicked() {
                            ctx.copy_text(message.clone());
                        }
                    });
                });
            if close {
                self.error = None;
            }
        }
    }

    fn dirty_dialog(&mut self, ctx: &egui::Context) {
        if self.pending.is_none() {
            return;
        }
        let mut decision = None;
        egui::Window::new("Сохранить изменения?").id(egui::Id::unique("dirty-dialog"))
            .collapsible(false).resizable(false).anchor(Align2::CENTER_CENTER, [0.0, 0.0])
            .show(ctx, |ui| {
                ui.label(format!("В документе «{}» есть несохранённые изменения.", self.editor.document.title));
                ui.label("Проект сохраняет текст, оформление и привязки изображений для продолжения работы.");
                ui.add_space(10.0);
                ui.horizontal(|ui| {
                    if ui.button("Сохранить проект").clicked() { decision = Some(0); }
                    if ui.button("Не сохранять").clicked() { decision = Some(1); }
                    if ui.button("Отмена").clicked() { decision = Some(2); }
                });
            });
        match decision {
            Some(0) if self.save_project(false) => {
                if let Some(action) = self.pending.take() {
                    self.perform(action, ctx);
                }
            }
            Some(1) => {
                if let Some(action) = self.pending.take() {
                    self.perform(action, ctx);
                }
            }
            Some(2) => {
                self.pending = None;
            }
            _ => {}
        }
    }

    fn settings_dialog(&mut self, ctx: &egui::Context) {
        if !self.settings_open {
            return;
        }
        let mut open = self.settings_open;
        let mut save = false;
        egui::Window::new("Настройки N1cePDF").id(egui::Id::unique("settings-dialog"))
            .open(&mut open).default_width(550.0).resizable(false)
            .anchor(Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
                ui.heading("Внешний вид");
                ui.horizontal(|ui| {
                    ui.label("Тема");
                    let old = self.settings.theme;
                    ui.selectable_value(&mut self.settings.theme, Theme::System, "Системная");
                    ui.selectable_value(&mut self.settings.theme, Theme::Light, "Светлая");
                    ui.selectable_value(&mut self.settings.theme, Theme::Dark, "Тёмная");
                    for (theme,label) in [(Theme::Amoled,"AMOLED"),(Theme::Sepia,"Sepia"),(Theme::Nord,"Nord"),(Theme::Dracula,"Dracula"),(Theme::Catppuccin,"Catppuccin")] {
                        ui.selectable_value(&mut self.settings.theme,theme,label);
                    }
                    if old != self.settings.theme { self.settings.apply_theme(ctx); }
                });
                ui.checkbox(&mut self.settings.restore_session,"Восстанавливать вкладки при запуске");
                ui.label("Язык интерфейса: русский");
                ui.add_space(12.0); ui.separator(); ui.heading("Локальные профили");
                let profiles: Vec<_> = self.settings.profiles.iter().map(|(id, p)| (id.clone(), p.name.clone())).collect();
                let selected_name = self.settings.profile().name.clone();
                egui::ComboBox::from_id_salt("active-profile").selected_text(selected_name).width(280.0).show_ui(ui, |ui| {
                    for (id, name) in &profiles { ui.selectable_value(&mut self.settings.active_profile, id.clone(), name); }
                });
                if self.editing_profile != self.settings.active_profile {
                    self.editing_profile = self.settings.active_profile.clone();
                    self.ocr_language_input = self.settings.profile().ocr_languages.join("+");
                    self.ocr_mode = self.settings.ocr_mode();
                }
                ui.horizontal(|ui| {
                    ui.label("Новый профиль");
                    ui.text_edit_singleline(&mut self.new_profile_name);
                    if ui.button("Создать").clicked() {
                        let name = self.new_profile_name.trim().to_owned();
                        if name.is_empty() { self.error = Some("Введите название профиля.".into()); }
                        else if self.settings.profiles.contains_key(&name) { self.error = Some("Профиль с таким именем уже существует.".into()); }
                        else {
                            let profile = Profile { name: name.clone(), ..self.settings.profile().clone() };
                            self.settings.profiles.insert(name.clone(), profile);
                            self.settings.active_profile = name;
                            self.new_profile_name.clear();
                        }
                    }
                });
                ui.add_space(8.0);
                ui.label(RichText::new("Распознавание текста").strong());
                ui.horizontal(|ui| {
                    ui.radio_value(&mut self.ocr_mode, OcrMode::Auto, "Автоматически");
                    ui.radio_value(&mut self.ocr_mode, OcrMode::Always, "Все страницы");
                    ui.radio_value(&mut self.ocr_mode, OcrMode::Never, "Без OCR");
                });
                ui.label("Языки OCR в профиле");
                ui.text_edit_singleline(&mut self.ocr_language_input);
                ui.label(RichText::new("Коды через +: eng+rus+ron. Нужны установленные языковые пакеты Tesseract.").small().weak());
                if ui.button("Показать установленные языки").clicked() {
                    let options = ImportOptions::default();
                    match n1ce_pdf::discover_ocr_languages(&options) {
                        Ok(languages) => self.status = format!("Установленные языки OCR: {}", languages.join(", ")),
                        Err(error) => self.error = Some(format!("Не удалось прочитать языки OCR: {error}")),
                    }
                }
                ui.add_space(12.0);
                ui.label("Профиль хранится на этом компьютере. Тема интерфейса не меняет цвета документа.");
                ui.horizontal(|ui| {
                    if ui.button("Сохранить настройки").clicked() { save = true; }
                    if ui.button("Закрыть").clicked() { self.settings_open = false; }
                });
            });
        if save {
            let languages: Vec<String> = self
                .ocr_language_input
                .split(['+', ',', ' '])
                .filter(|item| !item.is_empty())
                .map(str::to_owned)
                .collect();
            let mut candidate = self.settings.0.clone();
            candidate.profile_mut().ocr_languages = languages;
            candidate.profile_mut().ocr_mode = match self.ocr_mode {
                OcrMode::Auto => "auto",
                OcrMode::Always => "always",
                OcrMode::Never => "never",
            }
            .into();
            let result = candidate.validate().and_then(|_| {
                self.settings.0 = candidate;
                self.settings.save()
            });
            match result {
                Ok(()) => {
                    self.status = "Настройки сохранены".into();
                    self.settings_open = false;
                }
                Err(error) => self.error = Some(format!("Настройки не сохранены: {error}")),
            }
        }
        self.settings_open &= open;
    }

    fn page_dialog(&mut self, ctx: &egui::Context) {
        if !self.page_settings_open {
            return;
        }
        let mut open = true;
        let mut apply = false;
        egui::Window::new("Размер страницы и поля")
            .open(&mut open)
            .resizable(false)
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    if ui.button("A4").clicked() {
                        self.page_draft.width = 595.28;
                        self.page_draft.height = 841.89;
                    }
                    if ui.button("Letter").clicked() {
                        self.page_draft.width = 612.0;
                        self.page_draft.height = 792.0;
                    }
                    if ui.button("Сменить ориентацию").clicked() {
                        std::mem::swap(&mut self.page_draft.width, &mut self.page_draft.height);
                    }
                });
                egui::Grid::new("page-parameters")
                    .num_columns(2)
                    .show(ui, |ui| {
                        millimetres(ui, "Ширина", &mut self.page_draft.width, 20.0, 1000.0);
                        millimetres(ui, "Высота", &mut self.page_draft.height, 20.0, 1000.0);
                        millimetres(
                            ui,
                            "Поле слева",
                            &mut self.page_draft.margin_left,
                            0.0,
                            300.0,
                        );
                        millimetres(
                            ui,
                            "Поле справа",
                            &mut self.page_draft.margin_right,
                            0.0,
                            300.0,
                        );
                        millimetres(
                            ui,
                            "Поле сверху",
                            &mut self.page_draft.margin_top,
                            0.0,
                            300.0,
                        );
                        millimetres(
                            ui,
                            "Поле снизу",
                            &mut self.page_draft.margin_bottom,
                            0.0,
                            300.0,
                        );
                    });
                ui.add_space(10.0);
                ui.label("Новые параметры применяются ко всему редактируемому документу.");
                if ui.button("Применить").clicked() {
                    apply = true;
                }
            });
        if apply {
            let page = self.page_draft.clone();
            let result = self.editor.transact("Параметры страниц", |document| {
                page.validate()?;
                document.page = page;
                for paragraph in &mut document.paragraphs {
                    paragraph.page_settings = None;
                }
                Ok(())
            });
            match result {
                Ok(()) => {
                    self.changed();
                    open = false;
                }
                Err(error) => self.error = Some(format!("Параметры не применены: {error}")),
            }
        }
        self.page_settings_open = open;
    }

    fn import_dialog(&mut self, ctx: &egui::Context) {
        if !self.import_report_open {
            return;
        }
        let mut open = true;
        egui::Window::new("Отчёт об импорте").open(&mut open).default_width(740.0).default_height(490.0)
            .anchor(Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
            let report = &self.editor.document.import_report;
            if report.pages_total == 0 {
                ui.label("Документ создан в N1cePDF; импорт из PDF не выполнялся.");
                return;
            }
            ui.heading(format!("Обработано страниц: {} из {}", report.pages_processed, report.pages_total));
            ui.label("Проверяйте полноту текста и порядок чтения. Для сравнения доступен «Вид → Исходный PDF».");
            egui::ScrollArea::vertical().show(ui, |ui| {
                egui::Grid::new("import-pages").striped(true).num_columns(6).show(ui, |ui| {
                    for label in ["Страница", "Символов PDF", "Текст", "Знаков как картинок", "Изображений", "Проверка"] { ui.strong(label); }
                    ui.end_row();
                    for page in &report.pages {
                        ui.label(format!("{}", page.page_index + 1));
                        ui.label(format!("{}", page.native_chars));
                        ui.label(format!("{}{}", page.imported_chars, if page.ocr_chars > 0 { " (OCR)" } else { "" }));
                        ui.label(page.preserved_glyphs.to_string()).on_hover_text("Знаки без Unicode в исходном PDF сохранены изображениями; для них поиск и текстовое редактирование недоступны.");
                        ui.label(format!("{}", page.image_count));
                        ui.label(if page.needs_review { "Требуется" } else { "Без замечаний" });
                        ui.end_row();
                    }
                });
                ui.add_space(10.0);
                for warning in &report.warnings { ui.colored_label(Color32::from_rgb(200, 130, 35), warning); }
                for page in &report.pages {
                    for warning in &page.warnings { ui.label(format!("Страница {}: {warning}", page.page_index + 1)); }
                }
                let mut groups = std::collections::BTreeMap::new();
                for omitted in &report.omitted_regions {
                    *groups.entry((omitted.page_index, omitted.message.as_str())).or_insert(0usize) += 1;
                }
                for ((page, message), count) in groups {
                    ui.colored_label(Color32::from_rgb(190, 70, 50), format!("Страница {} · элементов: {}. {}", page + 1, count, message));
                }
                if let Some(plan) = &self.plan {
                    for warning in &plan.warnings { ui.label(warning); }
                }
            });
        });
        self.import_report_open = open;
    }

    fn export_warning_dialog(&mut self, ctx: &egui::Context) {
        if !self.export_warning_open {
            return;
        }
        let mut choice = None;
        egui::Window::new("Проверьте содержимое перед экспортом")
            .collapsible(false).resizable(false).default_width(540.0)
            .anchor(Align2::CENTER_CENTER, [0.0, 0.0]).show(ctx, |ui| {
                ui.label("При импорте отмечены элементы исходного PDF, которые не перенесены в редактируемый документ.");
                ui.label("Экспорт сохраняет текущую редактируемую версию. Отмеченные в отчёте векторные линии, границы таблиц и другие элементы могут отсутствовать в новом PDF.");
                ui.label("Сравните документ с «Вид → Исходный PDF». Проект .n1pdf хранит исходный PDF для сравнения.");
                ui.add_space(10.0);
                ui.horizontal_wrapped(|ui| {
                    if ui.button("Проверить отчёт").clicked() { choice = Some(0); }
                    if ui.button("Продолжить экспорт").clicked() { choice = Some(1); }
                    if ui.button("Отмена").clicked() { choice = Some(2); }
                });
            });
        if let Some(choice) = choice {
            self.export_warning_open = false;
            match choice {
                0 => self.import_report_open = true,
                1 => self.start_export_pdf(ctx),
                _ => {}
            }
        }
    }
}

fn millimetres(ui: &mut egui::Ui, label: &str, points: &mut f32, min: f32, max: f32) {
    let mut mm = *points * 25.4 / 72.0;
    ui.label(label);
    if ui
        .add(
            egui::DragValue::new(&mut mm)
                .range(min..=max)
                .speed(0.5)
                .suffix(" мм"),
        )
        .changed()
    {
        *points = mm * 72.0 / 25.4;
    }
    ui.end_row();
}
