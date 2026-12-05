use crate::{N1ceApp, app::WorkerResult};
use eframe::egui;
use n1ce_pdf::PhysicalPageEdit;
use std::sync::mpsc;

impl N1ceApp {
    pub(crate) fn physical_pages_toolbar(&mut self, ui: &mut egui::Ui) {
        if self.editor.document.source_pdf.is_none() {
            ui.label("Откройте PDF для работы с его исходными страницами.");
            return;
        }
        if !self.source_view {
            if ui.button("Показать исходный PDF").clicked() {
                self.source_view = true;
            }
            return;
        }
        ui.label(format!(
            "Исходная страница {} · результат в новом PDF",
            self.source_page + 1
        ));
        if ui.button("Поля формы…").clicked() {
            self.inspect_fields();
        }
        for (label, edit) in [
            ("Повернуть на 90°", PhysicalPageEdit::RotateClockwise),
            ("Пустая после", PhysicalPageEdit::InsertBlankAfter),
            ("Дублировать", PhysicalPageEdit::Duplicate),
            ("Раньше", PhysicalPageEdit::MoveEarlier),
            ("Позже", PhysicalPageEdit::MoveLater),
            ("Извлечь", PhysicalPageEdit::Extract),
            ("Удалить", PhysicalPageEdit::Delete),
            ("Вставить PDF после…", PhysicalPageEdit::InsertPdfAfter),
        ] {
            if ui.button(label).clicked() {
                self.page_copy_dialog(edit);
            }
        }
    }

    fn inspect_fields(&mut self) {
        let Some(source) = self.editor.document.source_pdf.clone() else {
            return;
        };
        if self.worker.is_some() {
            return;
        }
        let page = self.source_page;
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        self.busy = "Чтение полей формы…".into();
        std::thread::spawn(move || {
            let result = match n1ce_pdf::page_fields(&source, page) {
                Ok(fields) => WorkerResult::PageFields(page, fields),
                Err(e) => WorkerResult::Failed(format!("Страница {}: {e}", page + 1)),
            };
            let _ = tx.send(result);
        });
    }

    pub(crate) fn fields_dialog(&mut self, ctx: &egui::Context) {
        let Some((page, fields)) = &self.fields else {
            return;
        };
        let page = *page;
        let mut open = true;
        let mut edit = None;
        egui::Window::new(format!("Поля формы · страница {}", page + 1))
            .open(&mut open)
            .vscroll(true)
            .show(ctx, |ui| {
                if fields.checkboxes.is_empty() && fields.restrictions.is_empty() {
                    ui.label("На этой странице нет полей формы.");
                }
                if !fields.checkboxes.is_empty() {
                    ui.label("Выберите флажок и сохраните изменённую копию PDF.");
                }
                for f in &fields.checkboxes {
                    let mut value = f.checked;
                    if ui
                        .push_id(f.widget, |ui| ui.checkbox(&mut value, &f.label))
                        .inner
                        .changed()
                    {
                        edit = Some(PhysicalPageEdit::SetCheckbox {
                            widget: f.widget,
                            checked: value,
                        });
                    }
                }
                for message in &fields.restrictions {
                    ui.label(message);
                }
            });
        if !open {
            self.fields = None;
        }
        if let Some(edit) = edit {
            self.source_page = page;
            self.page_copy_dialog(edit);
        }
    }

    fn page_copy_dialog(&mut self, edit: PhysicalPageEdit) {
        let extra = if matches!(edit, PhysicalPageEdit::InsertPdfAfter) {
            let Some(p) = rfd::FileDialog::new()
                .add_filter("PDF", &["pdf"])
                .pick_file()
            else {
                return;
            };
            Some(p)
        } else {
            None
        };
        let name = self
            .input_path
            .as_deref()
            .and_then(|p| p.file_stem())
            .unwrap_or_default()
            .to_string_lossy();
        let suffix = if matches!(edit, PhysicalPageEdit::SetCheckbox { .. }) {
            "form"
        } else {
            "pages"
        };
        let Some(mut output) = rfd::FileDialog::new()
            .set_title("Сохранить результат операции с исходным PDF")
            .set_file_name(format!("{name}-{suffix}.pdf"))
            .add_filter("PDF", &["pdf"])
            .save_file()
        else {
            return;
        };
        if output.extension().is_none() {
            output.set_extension("pdf");
        }
        self.save_physical_copy(edit, extra, output);
    }

    pub(crate) fn save_physical_copy(
        &mut self,
        edit: PhysicalPageEdit,
        extra: Option<std::path::PathBuf>,
        output: std::path::PathBuf,
    ) {
        let Some(source) = self.editor.document.source_pdf.clone() else {
            return;
        };
        if self.worker.is_some() {
            return;
        }
        let target = output.canonicalize().unwrap_or_else(|_| output.clone());
        if self
            .input_path
            .iter()
            .chain(extra.iter())
            .any(|p| p.canonicalize().is_ok_and(|v| v == target))
        {
            self.error = Some("Выберите отдельный файл для результата операции.".into());
            return;
        }
        let page = self.source_page;
        let (tx, rx) = mpsc::channel();
        self.worker = Some(rx);
        self.busy = "Сохранение страниц PDF…".into();
        std::thread::spawn(move || {
            let result = (|| -> anyhow::Result<()> {
                let additional = extra.as_ref().map(std::fs::read).transpose()?;
                let bytes =
                    n1ce_pdf::edit_physical_page(&source, page, edit, additional.as_deref())?;
                n1ce_core::atomic_write(&output, &bytes)?;
                Ok(())
            })();
            let _ = tx.send(match result {
                Ok(()) => WorkerResult::PhysicalCopy(output),
                Err(e) => WorkerResult::Failed(format!("Страница {}: {e:#}", page + 1)),
            });
        });
    }
}
