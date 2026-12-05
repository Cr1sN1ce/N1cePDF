use crate::{
    app::N1ceApp,
    icons::{self, Icon},
    model::{EditorModel, rich_selection},
};
use eframe::egui::{self, Color32, Pos2, Rect, Sense, Stroke, StrokeKind, Vec2};
use egui_richedit::Laid;
use n1ce_core::{Command, ImagePatch, ImagePlacement, Position, Selection};
use n1ce_layout::{LayoutPlan, PlacedImage, layout_document};

impl N1ceApp {
    pub(crate) fn document_canvas(&mut self, ui: &mut egui::Ui) {
        egui::ScrollArea::both()
            .id_salt("document-scroll")
            .show(ui, |ui| {
                let mut model = EditorModel {
                    editor: &mut self.editor,
                    error: &mut self.error,
                };
                if ui.is_enabled() && self.rich.input(ui, &mut model) {
                    self.layout_dirty = true;
                    self.selected_image = None;
                    self.status = "Есть несохранённые изменения".into();
                }
                if self.layout_dirty || self.plan.is_none() {
                    self.plan = Some(layout_document(ui.ctx(), &self.editor.document));
                    self.layout_dirty = false;
                }
                let Some(plan) = self.plan.take() else {
                    return;
                };
                let margin = ((ui.available_width() - plan.size.x) * 0.5).max(20.0);
                let size = Vec2::new(plan.size.x + 2.0 * margin, plan.size.y + 48.0);
                let (surface, _) = ui.allocate_exact_size(size, Sense::hover());
                let offset = surface.min.to_vec2() + Vec2::new(margin, 24.0);
                if let Some(index) = self.navigation.page.take()
                    && let Some(page) = plan.pages.get(index)
                {
                    ui.scroll_to_rect(page.rect.translate(offset), Some(egui::Align::TOP));
                }
                if let Some(id) = self.navigation.paragraph.take()
                    && let Some(p) = plan.paragraphs.iter().find(|p| p.id == id)
                {
                    ui.scroll_to_rect(
                        Rect::from_min_size(p.origin + offset, egui::vec2(1., 24.)),
                        Some(egui::Align::Center),
                    );
                }
                for page in &plan.pages {
                    let rect = page.rect.translate(offset);
                    if self.settings.show_pages {
                        ui.painter().rect_filled(
                            rect.translate(Vec2::new(2.0, 4.0)),
                            1.0,
                            Color32::from_black_alpha(24),
                        );
                    }
                    ui.painter().rect_filled(rect, 1.0, Color32::WHITE);
                    if self.settings.show_pages {
                        ui.painter().rect_stroke(
                            rect,
                            1.0,
                            Stroke::new(1.0, Color32::from_gray(195)),
                            StrokeKind::Outside,
                        );
                        ui.painter().text(
                            rect.left_bottom() + Vec2::new(4.0, 5.0),
                            egui::Align2::LEFT_TOP,
                            format!("{}", page.index + 1),
                            egui::FontId::proportional(10.0),
                            ui.visuals().weak_text_color(),
                        );
                    }
                }
                for cell in &plan.table_cells {
                    ui.painter().rect_stroke(
                        cell.rect.translate(offset),
                        0.0,
                        Stroke::new(0.75, Color32::from_gray(115)),
                        StrokeKind::Inside,
                    );
                }
                for image in plan
                    .images
                    .iter()
                    .filter(|item| item.placement == ImagePlacement::BehindText)
                {
                    self.paint_image(ui, image, offset);
                }
                for paragraph in &plan.paragraphs {
                    let origin = paragraph.origin + offset;
                    let size = Vec2::new(
                        paragraph.galley.size().x.max(24.0),
                        paragraph.galley.size().y.max(14.0),
                    );
                    let rect = paragraph.hit_bounds.map_or_else(
                        || Rect::from_min_size(origin, size),
                        |rect| rect.translate(offset),
                    );
                    let response = ui.interact(
                        rect,
                        egui::Id::unique(("paragraph", paragraph.id)),
                        Sense::click_and_drag(),
                    );
                    if response.clicked() {
                        self.selected_image = None;
                    }
                    self.rich.paragraph(
                        ui,
                        &response,
                        &paragraph.id,
                        Laid {
                            galley: paragraph.galley.clone(),
                            map: paragraph.map.clone(),
                            origin,
                        },
                    );
                }
                for image in plan
                    .images
                    .iter()
                    .filter(|item| item.placement != ImagePlacement::BehindText)
                {
                    self.paint_image(ui, image, offset);
                }
                for image in &plan.images {
                    self.image_interaction(ui, image, offset, &plan);
                }
                self.sync_selection();
                if !ui.input(|i| i.pointer.primary_down()) {
                    self.image_edit_group = None;
                }
                self.plan = Some(plan);
            });
    }

    fn image_texture(&mut self, ctx: &egui::Context, asset_id: &str) -> Option<egui::TextureId> {
        let asset = self.editor.document.assets.get(asset_id)?;
        if let Some((saved, texture)) = self.textures.get(asset_id)
            && std::sync::Arc::ptr_eq(saved, asset)
        {
            return Some(texture.id());
        }
        match image::load_from_memory(&asset.bytes) {
            Ok(image) => {
                let rgba = image.to_rgba8();
                let color = egui::ColorImage::from_rgba_unmultiplied(
                    [rgba.width() as usize, rgba.height() as usize],
                    rgba.as_raw(),
                );
                let texture = ctx.load_texture(asset_id, color, egui::TextureOptions::LINEAR);
                let id = texture.id();
                self.textures
                    .insert(asset_id.to_owned(), (asset.clone(), texture));
                Some(id)
            }
            Err(error) => {
                self.error = Some(format!(
                    "Не удалось показать изображение {}: {error}",
                    asset.name
                ));
                None
            }
        }
    }

    fn paint_image(&mut self, ui: &egui::Ui, image: &PlacedImage, offset: Vec2) {
        let rect = image.rect.translate(offset);
        if !ui.is_rect_visible(rect) {
            return;
        }
        if let Some(texture) = self.image_texture(ui.ctx(), &image.asset_id) {
            let mut mesh = egui::Mesh::with_texture(texture);
            mesh.add_rect_with_uv(
                rect,
                Rect::from_min_max(Pos2::ZERO, Pos2::new(1.0, 1.0)),
                Color32::WHITE,
            );
            let angle = image.rotation.to_radians();
            if angle.abs() > f32::EPSILON {
                let (sin, cos) = angle.sin_cos();
                let center = rect.center();
                for vertex in &mut mesh.vertices {
                    let v = vertex.pos - center;
                    vertex.pos = center + Vec2::new(v.x * cos - v.y * sin, v.x * sin + v.y * cos);
                }
            }
            ui.painter().add(egui::Shape::mesh(mesh));
        } else {
            ui.painter()
                .rect_filled(rect, 2.0, Color32::from_rgb(245, 220, 220));
            ui.painter().text(
                rect.center(),
                egui::Align2::CENTER_CENTER,
                "Изображение недоступно",
                egui::FontId::proportional(11.0),
                Color32::DARK_RED,
            );
        }
    }

    fn image_interaction(
        &mut self,
        ui: &mut egui::Ui,
        image: &PlacedImage,
        offset: Vec2,
        plan: &LayoutPlan,
    ) {
        let rect = image.rect.translate(offset);
        let response = ui.interact(
            rect,
            egui::Id::unique(("image", image.image_id)),
            Sense::click_and_drag(),
        );
        if response.clicked() || response.secondary_clicked() || response.drag_started() {
            self.selected_image = Some(image.image_id);
            let selection = Selection::caret(Position {
                paragraph: image.paragraph,
                offset: image.offset,
            });
            let _ = self.editor.set_selection(selection);
            self.rich.select(rich_selection(selection));
        }
        response
            .clone()
            .on_hover_text("Перетащите к нужному месту текста. Правый клик — размер и обтекание.");
        response.context_menu(|ui| {
            ui.label(egui::RichText::new("Изображение").strong());
            self.image_commands(ui, image.image_id, true);
        });
        if response.dragged() {
            ui.ctx().set_cursor_icon(egui::CursorIcon::Grabbing);
        }
        if response.drag_stopped()
            && self.image_edit_group != Some(image.image_id)
            && let Some(pointer) = response.interact_pointer_pos()
            && let Some(to) = position_at(plan, pointer - offset)
        {
            self.command(Command::MoveImage {
                id: image.image_id,
                to,
            });
            self.rich.select(rich_selection(self.editor.selection));
        }
        if self.selected_image == Some(image.image_id) {
            let stroke = Stroke::new(1.5, Color32::from_rgb(47, 112, 211));
            ui.painter()
                .rect_stroke(rect.expand(2.0), 0.0, stroke, StrokeKind::Outside);
            let handle = Rect::from_center_size(rect.right_bottom(), Vec2::splat(11.0));
            ui.painter().rect_filled(handle, 1.0, stroke.color);
            let resize = ui.interact(
                handle.expand(3.0),
                egui::Id::unique(("image-resize", image.image_id)),
                Sense::drag(),
            );
            if resize.hovered() || resize.dragged() {
                ui.ctx().set_cursor_icon(egui::CursorIcon::ResizeNwSe);
            }
            if resize.dragged()
                && let Some(current) = self.editor.document.image(image.image_id).cloned()
            {
                let delta = ui.input(|i| i.pointer.delta());
                let width = (current.width + delta.x)
                    .clamp(12.0, self.editor.document.page.content_width());
                let height = if self.preserve_aspect {
                    current.height * width / current.width
                } else {
                    (current.height + delta.y).max(12.0)
                };
                let new_step = self.image_edit_group != Some(image.image_id);
                self.image_edit_group = Some(image.image_id);
                if let Err(error) = self.editor.execute_grouped(
                    Command::UpdateImage {
                        id: image.image_id,
                        patch: ImagePatch {
                            width: Some(width),
                            height: Some(height),
                            ..Default::default()
                        },
                    },
                    new_step,
                ) {
                    self.error = Some(error.to_string());
                } else {
                    self.layout_dirty = true;
                    self.rich.document_replaced();
                }
            }
        }
    }

    pub(crate) fn image_panel(&mut self, ui: &mut egui::Ui) {
        let Some(id) = self.selected_image else {
            return;
        };
        let Some(image) = self.editor.document.image(id).cloned() else {
            self.selected_image = None;
            return;
        };
        ui.horizontal(|ui| {
            ui.heading("Изображение");
            if ui.small_button("×").clicked() {
                self.selected_image = None;
            }
        });
        ui.separator();
        if let Some(asset) = self.editor.document.assets.get(&image.asset_id) {
            ui.label(&asset.name);
            ui.label(
                egui::RichText::new(format!("{} × {} px", asset.pixel_width, asset.pixel_height))
                    .small()
                    .weak(),
            );
        }
        ui.add_space(8.0);
        let mut width = image.width * 25.4 / 72.0;
        let mut height = image.height * 25.4 / 72.0;
        let mut width_changed = false;
        let mut height_changed = false;
        egui::Grid::new("image-size").num_columns(2).show(ui, |ui| {
            ui.label("Ширина");
            width_changed = ui
                .add(
                    egui::DragValue::new(&mut width)
                        .range(1.0..=2000.0)
                        .speed(0.5)
                        .suffix(" мм"),
                )
                .changed();
            ui.end_row();
            ui.label("Высота");
            height_changed = ui
                .add(
                    egui::DragValue::new(&mut height)
                        .range(1.0..=2000.0)
                        .speed(0.5)
                        .suffix(" мм"),
                )
                .changed();
            ui.end_row();
        });
        ui.checkbox(&mut self.preserve_aspect, "Сохранять пропорции");
        if width_changed || height_changed {
            let mut new_width = width * 72.0 / 25.4;
            let mut new_height = height * 72.0 / 25.4;
            if self.preserve_aspect {
                if width_changed {
                    new_height = image.height * new_width / image.width;
                } else {
                    new_width = image.width * new_height / image.height;
                }
            }
            self.command(Command::UpdateImage {
                id,
                patch: ImagePatch {
                    width: Some(new_width),
                    height: Some(new_height),
                    ..Default::default()
                },
            });
        }
        ui.add_space(10.0);
        ui.label(egui::RichText::new("Положение в тексте").strong());
        self.image_commands(ui, id, false);
        ui.separator();
        ui.label(egui::RichText::new("Перемещение").strong());
        ui.label("Перетащите изображение к нужному месту текста. Для изменения размера потяните за синий уголок.");
    }

    fn image_commands(&mut self, ui: &mut egui::Ui, id: u64, close_menu: bool) {
        let Some(image) = self.editor.document.image(id).cloned() else {
            return;
        };
        for (placement, icon, label) in [
            (ImagePlacement::Inline, Icon::Inline, "В строке с текстом"),
            (ImagePlacement::Block, Icon::Center, "Отдельной строкой"),
            (ImagePlacement::WrapLeft, Icon::Left, "Слева, текст справа"),
            (
                ImagePlacement::WrapRight,
                Icon::Right,
                "Справа, текст слева",
            ),
            (ImagePlacement::BehindText, Icon::Image, "За текстом"),
            (ImagePlacement::InFront, Icon::Image, "Перед текстом"),
        ] {
            if icons::button(ui, icon, label, image.placement == placement).clicked() {
                self.command(Command::UpdateImage {
                    id,
                    patch: ImagePatch {
                        placement: Some(placement),
                        ..Default::default()
                    },
                });
                if close_menu {
                    ui.close();
                }
            }
        }
        ui.separator();
        if icons::button(ui, Icon::Rotate, "Повернуть на 90°", false).clicked() {
            self.command(Command::UpdateImage {
                id,
                patch: ImagePatch {
                    rotation: Some((image.rotation + 90.0) % 360.0),
                    ..Default::default()
                },
            });
            if close_menu {
                ui.close();
            }
        }
        if icons::button(ui, Icon::Delete, "Удалить изображение", false).clicked()
        {
            self.command(Command::DeleteImage { id });
            self.selected_image = None;
            if close_menu {
                ui.close();
            }
        }
    }

    pub(crate) fn source_canvas(&mut self, ui: &mut egui::Ui) {
        let count = self.editor.document.source_pages.len();
        if count == 0 {
            ui.label("Исходные страницы недоступны");
            return;
        }
        let mut target = self.navigation.page.take();
        ui.horizontal_wrapped(|ui| {
            for (mode, title) in [(0, "Страница"), (1, "Непрерывно"), (2, "Разворот")]
            {
                if ui
                    .selectable_value(&mut self.source_mode, mode, title)
                    .changed()
                {
                    target = Some(self.source_page);
                }
            }
            ui.separator();
            if ui.button("⇤").clicked() {
                target = Some(0);
            }
            if ui.button("←").clicked() {
                target = Some(self.source_page.saturating_sub(1));
            }
            let mut number = self.source_page + 1;
            if ui
                .add(egui::DragValue::new(&mut number).range(1..=count))
                .changed()
            {
                target = Some(number - 1);
            }
            ui.label(format!("/ {count}"));
            if ui.button("→").clicked() {
                target = Some((self.source_page + 1).min(count - 1));
            }
            if ui.button("⇥").clicked() {
                target = Some(count - 1);
            }
            ui.separator();
            ui.selectable_value(&mut self.source_fit, 1, "По ширине");
            ui.selectable_value(&mut self.source_fit, 2, "Целиком");
            if ui.button("100%").clicked() {
                self.source_fit = 0;
                self.source_scale = 1.;
            }
            if ui
                .add(egui::Slider::new(&mut self.source_scale, 0.25..=3.).show_value(false))
                .changed()
            {
                self.source_fit = 0;
            }
            if ui.button("Редактировать").clicked() {
                self.enter_editing();
            }
        });
        if let Some(p) = target {
            self.source_page = p;
        }
        let columns = if self.source_mode == 2 { 2 } else { 1 };
        let first = if self.source_mode == 0 {
            self.source_page
        } else {
            0
        };
        let last = if self.source_mode == 0 {
            first + 1
        } else {
            count
        };
        let available = ui.available_size();
        let mut missing = None;
        let mut first_visible = None;
        egui::ScrollArea::both()
            .id_salt("pdf-original-pages")
            .show(ui, |ui| {
                for start in (first..last).step_by(columns) {
                    ui.horizontal(|ui| {
                        for index in start..(start + columns).min(last) {
                            let p = &self.editor.document.source_pages[index];
                            let width = ((available.x - 24.) / columns as f32 - 8.).max(24.);
                            let scale = match self.source_fit {
                                1 => width / p.width,
                                2 => (width / p.width).min((available.y - 12.).max(24.) / p.height),
                                _ => self.source_scale * 96. / 72.,
                            };
                            let (rect, _) = ui.allocate_exact_size(
                                Vec2::new(p.width * scale, p.height * scale),
                                Sense::hover(),
                            );
                            if target == Some(index) {
                                ui.scroll_to_rect(rect, Some(egui::Align::TOP));
                            }
                            if !ui.is_rect_visible(rect) {
                                continue;
                            }
                            first_visible.get_or_insert(index);
                            ui.painter().rect_filled(rect, 0., Color32::WHITE);
                            if let Some((_, image)) =
                                self.source_cache.iter().find(|(n, _)| *n == index)
                            {
                                ui.painter().image(
                                    image.id(),
                                    rect,
                                    Rect::from_min_max(Pos2::ZERO, Pos2::new(1., 1.)),
                                    Color32::WHITE,
                                );
                            } else {
                                missing.get_or_insert(index);
                            }
                        }
                    });
                }
            });
        if target.is_none()
            && let Some(index) = first_visible
        {
            self.source_page = index;
        }
        if let Some(index) = missing
            && self.worker.is_none()
            && self.error.is_none()
            && let Some(pdf) = self.editor.document.source_pdf.clone()
        {
            self.render_source_at(index, pdf);
        }
    }
}

fn position_at(plan: &LayoutPlan, point: Pos2) -> Option<Position> {
    let paragraph = plan.paragraphs.iter().min_by(|a, b| {
        let distance = |p: &n1ce_layout::LaidParagraph| {
            let rect = p
                .hit_bounds
                .unwrap_or_else(|| Rect::from_min_size(p.origin, p.galley.size()));
            let x = point.x.clamp(rect.left(), rect.right().max(rect.left()));
            let y = point.y.clamp(rect.top(), rect.bottom().max(rect.top()));
            (point - Pos2::new(x, y)).length_sq()
        };
        distance(a).total_cmp(&distance(b))
    })?;
    let cursor = paragraph.galley.cursor_from_pos(point - paragraph.origin);
    Some(Position {
        paragraph: paragraph.id,
        offset: paragraph.map.to_model(cursor.index.0),
    })
}
