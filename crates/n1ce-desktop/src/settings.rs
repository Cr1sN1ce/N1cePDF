//! GUI conveniences over the one shared settings schema in n1ce-core.
pub use n1ce_core::{Profile, Theme};
use std::ops::{Deref, DerefMut};

#[derive(Clone)]
pub struct Settings(pub n1ce_core::Settings, bool);

impl Deref for Settings {
    type Target = n1ce_core::Settings;
    fn deref(&self) -> &Self::Target {
        &self.0
    }
}
impl DerefMut for Settings {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.0
    }
}

impl Settings {
    pub fn load() -> (Self, Option<String>) {
        match n1ce_core::Settings::load(n1ce_core::Settings::config_path()) {
            Ok(settings) => (Self(settings, true), None),
            Err(error) => {
                let path = n1ce_core::Settings::config_path();
                let stamp = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map_or(0, |time| time.as_secs());
                let backup = path.with_extension(format!("unreadable-{stamp}.json"));
                let preserved = std::fs::copy(&path, &backup).is_ok();
                (
                    Self(n1ce_core::Settings::default(), preserved),
                    Some(format!(
                        "Настройки не прочитаны: {error}. Использованы значения по умолчанию. {}",
                        if preserved {
                            format!("Исходный файл сохранён: {}", backup.display())
                        } else {
                            "Исходный файл оставлен без изменений; автоматическое сохранение настроек отключено.".into()
                        }
                    )),
                )
            }
        }
    }

    pub fn save(&self) -> n1ce_core::Result<()> {
        if !self.1 {
            return Err(n1ce_core::CoreError::InvalidDocument(
                "Не удалось сохранить резервную копию исходных настроек; файл не перезаписан"
                    .into(),
            ));
        }
        self.0.save(n1ce_core::Settings::config_path())
    }

    pub fn remember(&mut self, path: std::path::PathBuf) {
        self.0.add_recent(path);
    }
    pub fn languages(&self) -> Vec<String> {
        self.0.profile().ocr_languages.clone()
    }
    pub fn ocr_mode(&self) -> n1ce_pdf::OcrMode {
        match self.0.profile().ocr_mode.as_str() {
            "always" => n1ce_pdf::OcrMode::Always,
            "never" => n1ce_pdf::OcrMode::Never,
            _ => n1ce_pdf::OcrMode::Auto,
        }
    }

    pub fn apply_theme(&self, ctx: &eframe::egui::Context) {
        use eframe::egui::{Color32, ThemePreference};
        ctx.set_theme(match self.theme {
            Theme::System => ThemePreference::System,
            Theme::Light | Theme::Sepia => ThemePreference::Light,
            Theme::Dark | Theme::Amoled | Theme::Nord | Theme::Dracula | Theme::Catppuccin => {
                ThemePreference::Dark
            }
        });
        ctx.all_styles_mut(|style| {
            type Palette = ([u8; 3], [u8; 3], [u8; 3]);
            let palette: Option<Palette> = match self.theme {
                Theme::Amoled => Some(([0, 0, 0], [16, 16, 16], [78, 133, 229])),
                Theme::Sepia => Some(([245, 236, 214], [230, 218, 190], [142, 100, 56])),
                Theme::Nord => Some(([46, 52, 64], [59, 66, 82], [94, 129, 172])),
                Theme::Dracula => Some(([40, 42, 54], [58, 60, 77], [139, 106, 195])),
                Theme::Catppuccin => Some(([30, 30, 46], [49, 50, 68], [129, 100, 175])),
                _ => None,
            };
            style.visuals = if style.visuals.dark_mode {
                eframe::egui::Visuals::dark()
            } else {
                eframe::egui::Visuals::light()
            };
            if let Some((bg, panel, accent)) = palette {
                let color = |v: [u8; 3]| Color32::from_rgb(v[0], v[1], v[2]);
                style.visuals.panel_fill = color(bg);
                style.visuals.window_fill = color(panel);
                style.visuals.widgets.inactive.bg_fill = color(panel);
                style.visuals.selection.bg_fill = color(accent);
            } else {
                style.visuals.selection.bg_fill = Color32::from_rgb(52, 110, 205);
            }
            style.spacing.item_spacing = eframe::egui::vec2(8.0, 7.0);
            style.spacing.button_padding = eframe::egui::vec2(10.0, 6.0);
            style.visuals.hyperlink_color = Color32::from_rgb(85, 151, 255);
        });
    }
}
