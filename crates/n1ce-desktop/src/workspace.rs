use crate::{N1ceApp, app::PendingAction, settings::Settings};
use eframe::egui::{self, Key, Modifiers};
use std::path::{Path, PathBuf};

struct DocumentTab {
    id: u64,
    path: Option<PathBuf>,
    app: N1ceApp,
}

#[derive(Clone, Copy, PartialEq)]
enum FilePage {
    Home,
    Open,
    Recent,
    New,
    Info,
    Export,
    About,
}

pub struct Workspace {
    thumbnails: crate::thumbnails::Thumbnails,
    tabs: Vec<DocumentTab>,
    active: usize,
    next_id: u64,
    settings: Settings,
    file: Option<FilePage>,
    closing: Vec<u64>,
    quit: bool,
    accepted_close: bool,
}

impl Workspace {
    pub fn new(ctx: &egui::Context, paths: Vec<PathBuf>) -> Self {
        let (settings, error) = Settings::load();
        n1ce_layout::install_fonts(ctx);
        settings.apply_theme(ctx);
        ctx.set_zoom_factor(settings.zoom);
        let restored = if paths.is_empty() && settings.restore_session {
            settings
                .session_files
                .iter()
                .filter(|p| p.is_file())
                .cloned()
                .collect()
        } else {
            paths
        };
        let mut this = Self {
            tabs: Vec::new(),
            thumbnails: Default::default(),
            active: 0,
            next_id: 0,
            settings,
            file: None,
            closing: vec![],
            quit: false,
            accepted_close: false,
        };
        for path in restored {
            this.open(ctx, path);
        }
        if this.tabs.is_empty() {
            this.add(ctx, None);
            this.file = Some(FilePage::Home);
        }
        if error.is_some() {
            this.tabs[this.active].app.error = error;
            this.file = None;
        }
        this
    }

    fn add(&mut self, _ctx: &egui::Context, path: Option<PathBuf>) {
        let mut app = N1ceApp::from_settings(self.settings.clone(), None, None);
        app.managed = true;
        if let Some(path) = &path {
            app.start_open(path.clone());
        }
        self.next_id += 1;
        self.tabs.push(DocumentTab {
            id: self.next_id,
            path,
            app,
        });
        self.active = self.tabs.len() - 1;
        self.file = None;
    }

    fn open(&mut self, ctx: &egui::Context, path: PathBuf) {
        let key = |p: &Path| p.canonicalize().unwrap_or_else(|_| p.to_owned());
        let target = key(&path);
        if let Some(index) = self.tabs.iter().position(|t| {
            t.path.as_deref().is_some_and(|p| key(p) == target)
                || t.app
                    .project_path
                    .as_deref()
                    .is_some_and(|p| key(p) == target)
        }) {
            self.active = index;
            self.file = None;
        } else {
            self.add(ctx, Some(path));
        }
    }

    fn browse(&mut self, ctx: &egui::Context) {
        if let Some(paths) = rfd::FileDialog::new()
            .add_filter("Документы N1cePDF", &["pdf", "n1pdf"])
            .pick_files()
        {
            for path in paths {
                self.open(ctx, path);
            }
        }
    }

    fn session_paths(&self) -> Vec<PathBuf> {
        self.tabs
            .iter()
            .filter_map(|t| t.app.project_path.clone().or_else(|| t.path.clone()))
            .collect()
    }

    fn close_tabs(&mut self, ids: Vec<u64>, quit: bool) {
        self.closing = ids;
        self.quit = quit;
        self.file = None;
    }

    fn closing_dialog(&mut self, ctx: &egui::Context) {
        if self.closing.is_empty() {
            return;
        }
        if self
            .tabs
            .iter()
            .any(|t| self.closing.contains(&t.id) && t.app.worker.is_some())
        {
            ctx.request_repaint_after(std::time::Duration::from_millis(70));
            return;
        }
        if let Some(index) = self
            .tabs
            .iter()
            .position(|t| self.closing.contains(&t.id) && t.app.error.is_some())
        {
            self.active = index;
            self.closing.clear();
            self.quit = false;
            return;
        }
        let dirty: Vec<_> = self
            .tabs
            .iter()
            .enumerate()
            .filter(|(_, t)| self.closing.contains(&t.id) && t.app.editor.is_dirty())
            .map(|(i, t)| (i, t.app.editor.document.title.clone()))
            .collect();
        let mut finish = dirty.is_empty();
        if !finish {
            egui::Window::new("Сохранить изменения?")
                .collapsible(false)
                .show(ctx, |ui| {
                    for (_, title) in &dirty {
                        ui.label(title);
                    }
                    ui.horizontal(|ui| {
                        if ui.button("Сохранить все").clicked() {
                            finish = true;
                            for (i, _) in &dirty {
                                self.active = *i;
                                let app = &mut self.tabs[*i].app;
                                app.settings = self.settings.clone();
                                let saved = app.save_project(false);
                                self.settings = app.settings.clone();
                                if !saved {
                                    self.closing.clear();
                                    self.quit = false;
                                    finish = false;
                                    break;
                                }
                            }
                        }
                        if ui.button("Закрыть без сохранения").clicked() {
                            finish = true;
                        }
                        if ui.button("Отмена").clicked() {
                            self.closing.clear();
                            self.quit = false;
                        }
                    });
                });
        }
        if !finish {
            return;
        }
        if self.quit {
            self.settings.session_files = self.session_paths();
            let _ = self.settings.save();
            self.accepted_close = true;
            ctx.send_viewport_cmd(egui::ViewportCommand::Close);
        } else {
            let selected = self.tabs[self.active].id;
            self.tabs.retain(|t| !self.closing.contains(&t.id));
            self.active = self
                .tabs
                .iter()
                .position(|t| t.id == selected)
                .unwrap_or(self.active.min(self.tabs.len().saturating_sub(1)));
            if self.tabs.is_empty() {
                self.add(ctx, None);
                self.file = Some(FilePage::Home);
            }
        }
        self.closing.clear();
    }

    fn tab_bar(&mut self, ui: &mut egui::Ui) {
        let mut close = Vec::new();
        let mut reorder = None;
        egui::ScrollArea::horizontal()
            .id_salt("document-tabs")
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    for (i, tab) in self.tabs.iter().enumerate() {
                        let name = tab
                            .app
                            .project_path
                            .as_ref()
                            .or(tab.path.as_ref())
                            .and_then(|p| p.file_name())
                            .map(|n| n.to_string_lossy().into_owned())
                            .unwrap_or_else(|| tab.app.editor.document.title.clone());
                        let response = ui.add(
                            egui::Button::selectable(
                                self.active == i,
                                format!(
                                    "{}{name}",
                                    if tab.app.editor.is_dirty() {
                                        "● "
                                    } else {
                                        ""
                                    }
                                ),
                            )
                            .sense(egui::Sense::click_and_drag()),
                        );
                        if response.clicked() {
                            self.active = i;
                            self.file = None;
                        }
                        if response.middle_clicked() {
                            close = vec![tab.id];
                        }
                        if response.drag_started() {
                            response.dnd_set_drag_payload(tab.id);
                        }
                        if let Some(source) = response.dnd_release_payload::<u64>() {
                            reorder = Some((*source, i));
                        }
                        response.context_menu(|ui| {
                            for (label, ids) in [
                                ("Закрыть", vec![tab.id]),
                                (
                                    "Закрыть остальные",
                                    self.tabs
                                        .iter()
                                        .filter(|t| t.id != tab.id)
                                        .map(|t| t.id)
                                        .collect(),
                                ),
                                (
                                    "Закрыть справа",
                                    self.tabs.iter().skip(i + 1).map(|t| t.id).collect(),
                                ),
                                ("Закрыть все", self.tabs.iter().map(|t| t.id).collect()),
                            ] {
                                if ui.button(label).clicked() {
                                    close = ids;
                                    ui.close();
                                }
                            }
                        });
                    }
                    if ui.button("+").on_hover_text("Новый документ").clicked() {
                        self.add(ui.ctx(), None);
                    }
                })
            });
        if let Some((id, dest)) = reorder
            && let Some(src) = self.tabs.iter().position(|t| t.id == id)
        {
            let active = self.tabs[self.active].id;
            let tab = self.tabs.remove(src);
            self.tabs.insert(dest, tab);
            self.active = self.tabs.iter().position(|t| t.id == active).unwrap();
        }
        if !close.is_empty() {
            self.close_tabs(close, false);
        }
    }

    fn backstage(&mut self, ui: &mut egui::Ui, page: FilePage) {
        let ctx = ui.ctx().clone();
        let app = &mut self.tabs[self.active].app;
        let mut close = false;
        let mut quit = false;
        egui::Panel::left("file-navigation")
            .default_size(190.)
            .show(ui, |ui| {
                if ui.button("←  К документу").clicked() {
                    self.file = None;
                }
                ui.separator();
                for (item, label) in [
                    (FilePage::Home, "Главная"),
                    (FilePage::New, "Создать"),
                    (FilePage::Open, "Открыть"),
                    (FilePage::Recent, "Недавние"),
                    (FilePage::Info, "Сведения"),
                    (FilePage::Export, "Экспорт"),
                    (FilePage::About, "О программе"),
                ] {
                    if ui.selectable_label(page == item, label).clicked() {
                        self.file = Some(item);
                    }
                }
                ui.separator();
                for (label, as_new) in [("Сохранить проект", false), ("Сохранить как…", true)]
                {
                    if ui.button(label).clicked() {
                        app.save_project(as_new);
                        self.file = None;
                    }
                }
                if ui.button("Настройки").clicked() {
                    app.settings_open = true;
                    self.file = None;
                }
                if ui.button("Закрыть документ").clicked() {
                    close = true;
                }
                if ui.button("Выход").clicked() {
                    quit = true;
                }
            });
        if quit {
            self.close_tabs(self.tabs.iter().map(|t| t.id).collect(), true);
            return;
        }
        if close {
            self.close_tabs(vec![self.tabs[self.active].id], false);
            return;
        }
        egui::CentralPanel::default().show(ui, |ui| match page {
            FilePage::Home | FilePage::Open | FilePage::Recent => {
                ui.heading(match page {
                    FilePage::Home => "N1cePDF",
                    FilePage::Open => "Открыть документ",
                    _ => "Недавние документы",
                });
                ui.horizontal(|ui| {
                    if ui.button("Обзор…").clicked() {
                        self.browse(&ctx);
                    }
                    if ui.button("Пустой документ").clicked() {
                        self.add(&ctx, None);
                    }
                });
                let mut files = self.settings.pinned_files.clone();
                for p in &self.settings.recent_files {
                    if !files.contains(p) {
                        files.push(p.clone());
                    }
                }
                egui::ScrollArea::vertical().show(ui, |ui| {
                    for p in files {
                        ui.horizontal(|ui| {
                            let preview_clicked = self.thumbnails.show(ui, &p);
                            let pinned = self.settings.pinned_files.contains(&p);
                            if ui
                                .button(if pinned { "★" } else { "☆" })
                                .on_hover_text("Закрепить / открепить")
                                .clicked()
                            {
                                if pinned {
                                    self.settings.pinned_files.retain(|v| v != &p);
                                } else {
                                    self.settings.pinned_files.push(p.clone());
                                }
                                let _ = self.settings.save();
                            }
                            if ui
                                .button(p.file_name().unwrap_or_default().to_string_lossy())
                                .on_hover_text(p.display().to_string())
                                .clicked()
                                || preview_clicked
                            {
                                self.open(&ctx, p);
                            }
                        });
                    }
                });
            }
            FilePage::New => {
                ui.heading("Новый документ");
                if ui.button("Создать и выбрать параметры страницы…").clicked()
                {
                    self.add(&ctx, None);
                    let app = &mut self.tabs[self.active].app;
                    app.page_draft = app.editor.document.page.clone();
                    app.page_settings_open = true;
                }
            }
            FilePage::Info => {
                let t = &self.tabs[self.active];
                ui.heading(&t.app.editor.document.title);
                if let Some(p) = t.app.project_path.as_ref().or(t.path.as_ref()) {
                    ui.label(p.display().to_string());
                    if let Ok(m) = p.metadata() {
                        ui.label(format!("Размер файла: {} байт", m.len()));
                    }
                }
                ui.label(format!(
                    "Страниц исходного PDF: {}",
                    t.app.editor.document.source_pages.len()
                ));
                if let Some(plan) = &t.app.plan {
                    ui.label(format!(
                        "Страниц редактируемого документа: {}",
                        plan.pages.len()
                    ));
                }
                for (k, v) in &t.app.source_info.properties {
                    ui.label(format!("{k}: {v}"));
                }
                ui.label(if t.app.editor.is_dirty() {
                    "Есть несохранённые изменения"
                } else {
                    "Нет несохранённых изменений"
                });
            }
            FilePage::Export => {
                ui.heading("Экспорт PDF");
                if ui.button("Экспортировать PDF…").clicked() {
                    self.file = None;
                    self.tabs[self.active].app.export_pdf(&ctx);
                }
            }
            FilePage::About => {
                ui.heading("N1cePDF");
                ui.label(env!("CARGO_PKG_VERSION"));
                ui.hyperlink("https://github.com/Cr1sN1ce/N1cePDF");
            }
        });
    }

    pub fn show(&mut self, ui: &mut egui::Ui) {
        let ctx = ui.ctx().clone();
        if ctx.input(|i| i.viewport().close_requested()) && !self.accepted_close {
            ctx.send_viewport_cmd(egui::ViewportCommand::CancelClose);
            if self.closing.is_empty() {
                self.close_tabs(self.tabs.iter().map(|t| t.id).collect(), true);
            }
        }
        for t in &mut self.tabs {
            if t.app.worker.is_some() {
                t.app.settings = self.settings.clone();
                t.app.poll_worker(&ctx);
                self.settings = t.app.settings.clone();
                ctx.request_repaint_after(std::time::Duration::from_millis(70));
            }
        }
        if self.closing.is_empty()
            && let Some((i, path)) =
                self.tabs
                    .iter()
                    .enumerate()
                    .find_map(|(i, t)| match &t.app.workspace_action {
                        Some(PendingAction::OpenResult(path)) => Some((i, path.clone())),
                        _ => None,
                    })
        {
            self.tabs[i].app.workspace_action = None;
            self.open(&ctx, path);
        }
        if !self.closing.is_empty() {
            self.closing_dialog(&ctx);
            return;
        }
        if self.file.is_some() && ctx.input_mut(|i| i.consume_key(Modifiers::NONE, Key::Escape)) {
            self.file = None;
        }
        if self.file.is_none() && self.tabs[self.active].app.can_interact() {
            if ctx.input_mut(|i| i.consume_key(Modifiers::COMMAND, Key::W)) {
                self.close_tabs(vec![self.tabs[self.active].id], false);
                return;
            }
            if ctx.input_mut(|i| i.consume_key(Modifiers::COMMAND, Key::Q)) {
                self.close_tabs(self.tabs.iter().map(|t| t.id).collect(), true);
                return;
            }
        }
        if self.file.is_none() {
            egui::Panel::top("open-documents").show(ui, |ui| self.tab_bar(ui));
        }
        self.tabs[self.active].app.settings = self.settings.clone();
        if let Some(page) = self.file {
            let old = self.active;
            self.backstage(ui, page);
            // Project saves add an entry to the settings shared by every tab.
            if self.tabs[old].app.settings.recent_files != self.settings.recent_files {
                self.settings.recent_files = self.tabs[old].app.settings.recent_files.clone();
            }
        } else {
            let t = &mut self.tabs[self.active];
            ui.push_id(t.id, |ui| t.app.show(ui));
            self.settings = t.app.settings.clone();
            match t.app.workspace_action.take() {
                Some(PendingAction::New) => self.add(&ctx, None),
                Some(PendingAction::OpenDialog) => self.browse(&ctx),
                Some(PendingAction::OpenResult(path)) => self.open(&ctx, path),
                Some(PendingAction::FileMenu) => self.file = Some(FilePage::Home),
                Some(PendingAction::Quit) => {
                    self.close_tabs(self.tabs.iter().map(|t| t.id).collect(), true)
                }
                None => {}
            }
        }
    }
}

impl eframe::App for Workspace {
    fn ui(&mut self, ui: &mut egui::Ui, _: &mut eframe::Frame) {
        self.show(ui);
    }
}

/// Drive the same tab manager, page cache and file menu as the native window.
/// Results contain aggregate counts only, so private text stays in the inputs.
pub fn verify_workspace(output: &Path, paths: Vec<PathBuf>) -> anyhow::Result<()> {
    use anyhow::{Context, ensure};
    ensure!(paths.len() >= 2, "Pass two or more distinct PDF files");
    let ctx = egui::Context::default();
    let mut ws = Workspace::new(&ctx, paths.clone());
    let frame = |ws: &mut Workspace| {
        let input = egui::RawInput {
            screen_rect: Some(egui::Rect::from_min_size(
                egui::Pos2::ZERO,
                egui::vec2(1180., 820.),
            )),
            ..Default::default()
        };
        ctx.run_ui(input, |ui| ws.show(ui)).textures_delta.clear();
    };
    std::fs::create_dir_all(output)?;
    let mut reports = Vec::new();
    for path in &paths {
        ws.open(&ctx, path.clone());
        ensure!(ws.tabs.len() == paths.len(), "Duplicate tab created");
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(90);
        loop {
            frame(&mut ws);
            let app = &ws.tabs[ws.active].app;
            ensure!(app.error.is_none(), "Import failed: {:?}", app.error);
            if app.editor.document.source_pdf.is_some() {
                break;
            }
            ensure!(std::time::Instant::now() < deadline, "Open timed out");
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        let app = &mut ws.tabs[ws.active].app;
        ensure!(app.source_view, "PDF did not open in Original view");
        let pages = app.editor.document.source_pages.len();
        ensure!(
            pages > 0 && pages == app.editor.document.import_report.pages_processed,
            "Incomplete page traversal"
        );
        app.source_mode = 0;
        let started = std::time::Instant::now();
        for index in 0..pages {
            ws.tabs[ws.active].app.navigation.page = Some(index);
            loop {
                frame(&mut ws);
                let app = &ws.tabs[ws.active].app;
                ensure!(app.error.is_none(), "Rendering failed: {:?}", app.error);
                if app
                    .source_cache
                    .iter()
                    .any(|(i, t)| *i == index && t.size()[0] > 0)
                {
                    break;
                }
                ensure!(
                    std::time::Instant::now() < deadline,
                    "Page {} timed out",
                    index + 1
                );
                std::thread::sleep(std::time::Duration::from_millis(8));
            }
        }
        let app = &mut ws.tabs[ws.active].app;
        app.enter_editing();
        app.import_report_open = false;
        frame(&mut ws);
        let app = &mut ws.tabs[ws.active].app;
        let mut fonts = std::collections::BTreeMap::new();
        for p in &app.editor.document.paragraphs {
            for run in &p.runs {
                if let n1ce_core::Inline::Text(text) = run {
                    fonts
                        .entry(text.style.font_family.clone())
                        .or_insert_with(|| n1ce_layout::resolve_font_key(&text.style));
                }
            }
        }
        let original = app.editor.document.text();
        ensure!(
            app.command(n1ce_core::Command::Replace {
                range: app.editor.selection,
                text: "Ștest".into()
            }),
            "Edit failed"
        );
        let caret = app.editor.selection;
        ws.file = Some(FilePage::Info);
        frame(&mut ws);
        ws.file = None;
        ws.open(
            &ctx,
            paths
                .iter()
                .find(|p| *p != path)
                .context("Missing second tab")?
                .clone(),
        );
        frame(&mut ws);
        ws.open(&ctx, path.clone());
        let app = &mut ws.tabs[ws.active].app;
        ensure!(
            app.editor.selection == caret && app.editor.is_dirty(),
            "Tab lost the draft or caret"
        );
        app.undo();
        ensure!(
            app.editor.document.text() == original,
            "Undo changed original text"
        );
        reports.push(serde_json::json!({"pages_rendered":pages,"tables":app.editor.document.tables.len(),
            "source_families":fonts,"traversal_ms":started.elapsed().as_millis(),"tab_undo":"passed"}));
        let copy = output.join(format!("physical-{}.pdf", reports.len()));
        app.source_page = 0;
        app.save_physical_copy(
            n1ce_pdf::PhysicalPageEdit::RotateClockwise,
            None,
            copy.clone(),
        );
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(50);
        loop {
            frame(&mut ws);
            let tab = &ws.tabs[ws.active];
            ensure!(
                tab.app.error.is_none(),
                "Source page operation failed: {:?}",
                tab.app.error
            );
            if tab.path.as_ref() == Some(&copy) && tab.app.editor.document.source_pdf.is_some() {
                break;
            }
            ensure!(
                std::time::Instant::now() < deadline,
                "Saved page copy did not reopen"
            );
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        ensure!(
            ws.tabs[ws.active].app.editor.document.source_pages.len() == pages,
            "Physical copy lost pages"
        );
        let id = ws.tabs[ws.active].id;
        ws.close_tabs(vec![id], false);
        while !ws.closing.is_empty() {
            frame(&mut ws);
            ensure!(
                std::time::Instant::now() < deadline,
                "Could not close verified copy"
            );
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
    }
    std::fs::create_dir_all(output)?;
    std::fs::write(
        output.join("workspace-test.json"),
        serde_json::to_vec_pretty(&reports)?,
    )?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use n1ce_core::Command;
    #[test]
    fn tab_switch_and_file_menu_keep_dirty_document_selection_and_history() {
        let ctx = egui::Context::default();
        let mut ws = Workspace::new(&ctx, vec![]);
        ws.tabs.clear();
        ws.add(&ctx, None);
        let app = &mut ws.tabs[0].app;
        let original = app.editor.selection;
        app.command(Command::Replace {
            range: original,
            text: "prima linie\\nalt paragraf".into(),
        });
        let caret = app.editor.selection;
        ws.add(&ctx, None);
        assert!(!ws.tabs[1].app.editor.is_dirty());
        ws.active = 0;
        ws.file = Some(FilePage::Info);
        ctx.run_ui(Default::default(), |ui| ws.show(ui))
            .textures_delta
            .clear();
        ws.file = None;
        assert_eq!(ws.tabs[0].app.editor.selection, caret);
        assert!(ws.tabs[0].app.editor.can_undo());
        ws.close_tabs(vec![ws.tabs[1].id], false);
        ws.closing_dialog(&ctx);
        assert_eq!(ws.tabs.len(), 1);
        assert!(ws.tabs[0].app.editor.is_dirty());
    }
}
