use eframe::egui::{self, Color32, Pos2, Rect, Response, Sense, Stroke, Ui, Vec2};

#[derive(Clone, Copy)]
pub enum Icon {
    Image,
    Inline,
    Left,
    Right,
    Center,
    Delete,
    Rotate,
}

pub fn button(ui: &mut Ui, icon: Icon, label: &str, selected: bool) -> Response {
    let (rect, response) = ui.allocate_exact_size(
        Vec2::new(ui.available_width().clamp(180.0, 280.0), 29.0),
        Sense::click(),
    );
    let style = ui.style().interact_selectable(&response, selected);
    if response.hovered() || selected {
        ui.painter().rect_filled(rect, 4.0, style.bg_fill);
    }
    draw(
        ui,
        icon,
        Rect::from_min_size(rect.min + Vec2::new(6.0, 5.0), Vec2::splat(19.0)),
        style.text_color(),
    );
    ui.painter().text(
        rect.min + Vec2::new(33.0, 14.5),
        egui::Align2::LEFT_CENTER,
        label,
        egui::FontId::proportional(13.0),
        style.text_color(),
    );
    response
}

fn draw(ui: &Ui, icon: Icon, rect: Rect, ink: Color32) {
    let p = ui.painter();
    let stroke = Stroke::new(1.5, ink);
    let at = |x: f32, y: f32| Pos2::new(rect.left() + x, rect.top() + y);
    match icon {
        Icon::Image => {
            p.rect_stroke(rect.shrink(1.0), 2.0, stroke, egui::StrokeKind::Inside);
            p.line_segment([at(2.0, 15.0), at(7.0, 9.0)], stroke);
            p.line_segment([at(7.0, 9.0), at(12.0, 15.0)], stroke);
            p.circle_filled(at(13.0, 5.0), 2.0, ink);
        }
        Icon::Inline => {
            p.line_segment([at(1.0, 14.0), at(6.0, 14.0)], stroke);
            p.rect_stroke(
                Rect::from_min_max(at(7.0, 5.0), at(13.0, 15.0)),
                0.0,
                stroke,
                egui::StrokeKind::Inside,
            );
            p.line_segment([at(14.0, 14.0), at(18.0, 14.0)], stroke);
        }
        Icon::Left | Icon::Right | Icon::Center => {
            let (x0, x1) = match icon {
                Icon::Left => (1.0, 7.0),
                Icon::Right => (12.0, 18.0),
                _ => (6.0, 13.0),
            };
            p.rect_stroke(
                Rect::from_min_max(at(x0, 2.0), at(x1, 11.0)),
                0.0,
                stroke,
                egui::StrokeKind::Inside,
            );
            for y in [4.0, 8.0] {
                if x0 > 2.0 {
                    p.line_segment([at(1.0, y), at(x0 - 2.0, y)], stroke);
                }
                if x1 < 17.0 {
                    p.line_segment([at(x1 + 2.0, y), at(18.0, y)], stroke);
                }
            }
            p.line_segment([at(1.0, 15.0), at(18.0, 15.0)], stroke);
        }
        Icon::Delete => {
            p.rect_stroke(
                Rect::from_min_max(at(5.0, 5.0), at(14.0, 17.0)),
                1.0,
                stroke,
                egui::StrokeKind::Inside,
            );
            p.line_segment([at(3.0, 4.0), at(16.0, 4.0)], stroke);
            p.line_segment([at(7.0, 1.0), at(12.0, 1.0)], stroke);
        }
        Icon::Rotate => {
            p.circle_stroke(rect.center(), 6.5, stroke);
            p.line_segment([at(10.0, 1.0), at(15.0, 2.0)], stroke);
            p.line_segment([at(15.0, 2.0), at(13.0, 7.0)], stroke);
        }
    }
}
