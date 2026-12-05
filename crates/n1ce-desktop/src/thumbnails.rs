use eframe::egui;
use std::{
    collections::VecDeque,
    path::{Path, PathBuf},
    sync::mpsc,
    time::SystemTime,
};

type Stamp = Option<(u64, SystemTime)>;
struct Thumbnail {
    path: PathBuf,
    stamp: Stamp,
    texture: Option<egui::TextureHandle>,
}
type ThumbnailResult = (PathBuf, Stamp, Option<n1ce_pdf::RenderedPage>);

#[derive(Default)]
pub(crate) struct Thumbnails {
    entries: VecDeque<Thumbnail>,
    pending: Option<mpsc::Receiver<ThumbnailResult>>,
}

impl Thumbnails {
    pub fn show(&mut self, ui: &mut egui::Ui, path: &Path) -> bool {
        if !path
            .extension()
            .is_some_and(|ext| ext.eq_ignore_ascii_case("pdf"))
        {
            return false;
        }
        let (rect, response) = ui.allocate_exact_size(egui::vec2(70., 68.), egui::Sense::click());
        if !ui.is_rect_visible(rect) {
            return false;
        }
        let stamp = path
            .metadata()
            .ok()
            .and_then(|m| Some((m.len(), m.modified().ok()?)));
        if let Some(rx) = &self.pending {
            match rx.try_recv() {
                Ok((p, s, image)) => {
                    self.pending = None;
                    let texture = image.map(|img| {
                        ui.ctx().load_texture(
                            "recent-pdf",
                            egui::ColorImage::from_rgba_unmultiplied(
                                [img.width as usize, img.height as usize],
                                &img.rgba,
                            ),
                            egui::TextureOptions::LINEAR,
                        )
                    });
                    self.entries.retain(|t| t.path != p);
                    self.entries.push_back(Thumbnail {
                        path: p,
                        stamp: s,
                        texture,
                    });
                    if self.entries.len() > 48 {
                        self.entries.pop_front();
                    }
                }
                Err(mpsc::TryRecvError::Disconnected) => self.pending = None,
                Err(mpsc::TryRecvError::Empty) => {}
            }
        }
        if let Some(entry) = self
            .entries
            .iter()
            .find(|t| t.path == path && t.stamp == stamp)
        {
            if let Some(texture) = &entry.texture {
                let size = texture.size_vec2();
                let scale = (rect.width() / size.x).min(rect.height() / size.y);
                ui.painter().image(
                    texture.id(),
                    egui::Rect::from_center_size(rect.center(), size * scale),
                    egui::Rect::from_min_max(egui::Pos2::ZERO, egui::pos2(1., 1.)),
                    egui::Color32::WHITE,
                );
            }
        } else if self.pending.is_none() && stamp.is_some() {
            let path = path.to_owned();
            let (tx, rx) = mpsc::channel();
            self.pending = Some(rx);
            let ctx = ui.ctx().clone();
            std::thread::spawn(move || {
                let image = n1ce_pdf::render_file_thumbnail(&path).ok();
                let _ = tx.send((path, stamp, image));
                ctx.request_repaint();
            });
        }
        response.clicked()
    }
}
