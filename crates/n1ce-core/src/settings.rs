use crate::{CoreError, Result, atomic_write};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub enum Theme {
    #[default]
    System,
    Light,
    Dark,
    Amoled,
    Sepia,
    Nord,
    Dracula,
    Catppuccin,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Profile {
    pub name: String,
    pub ocr_languages: Vec<String>,
    pub ocr_mode: String,
    pub default_font: String,
    pub default_font_size: f32,
    pub export_dpi: u32,
}

impl Default for Profile {
    fn default() -> Self {
        Self {
            name: "Default".into(),
            ocr_languages: vec!["eng".into()],
            ocr_mode: "auto".into(),
            default_font: "Arial".into(),
            default_font_size: 12.0,
            export_dpi: 150,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub schema_version: u32,
    pub ui_language: String,
    pub theme: Theme,
    pub active_profile: String,
    pub profiles: BTreeMap<String, Profile>,
    pub autosave_seconds: u64,
    pub restore_session: bool,
    pub zoom: f32,
    pub show_pages: bool,
    pub recent_files: Vec<PathBuf>,
    pub pinned_files: Vec<PathBuf>,
    pub session_files: Vec<PathBuf>,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            schema_version: 1,
            ui_language: "ru".into(),
            theme: Theme::System,
            active_profile: "default".into(),
            profiles: BTreeMap::from([("default".into(), Profile::default())]),
            autosave_seconds: 60,
            restore_session: true,
            zoom: 1.0,
            show_pages: true,
            recent_files: vec![],
            pinned_files: vec![],
            session_files: vec![],
        }
    }
}

impl Settings {
    pub fn profile(&self) -> &Profile {
        &self.profiles[&self.active_profile]
    }

    pub fn profile_mut(&mut self) -> &mut Profile {
        self.profiles
            .get_mut(&self.active_profile)
            .expect("validated active profile exists")
    }

    pub fn validate(&self) -> Result<()> {
        if self.schema_version != 1 {
            return Err(CoreError::UnsupportedVersion(self.schema_version));
        }
        if self.ui_language.trim().is_empty()
            || !self.profiles.contains_key(&self.active_profile)
            || !self.zoom.is_finite()
            || !(0.1..=8.0).contains(&self.zoom)
        {
            return Err(CoreError::InvalidDocument(
                "Invalid settings language or active profile".into(),
            ));
        }
        for profile in self.profiles.values() {
            if profile.name.trim().is_empty()
                || !matches!(profile.ocr_mode.as_str(), "auto" | "always" | "never")
                || profile.default_font.trim().is_empty()
                || !profile.default_font_size.is_finite()
                || !(0.5..=4096.0).contains(&profile.default_font_size)
                || !(36..=1200).contains(&profile.export_dpi)
                || profile.ocr_languages.iter().any(|name| {
                    name.is_empty()
                        || !name
                            .chars()
                            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
                })
            {
                return Err(CoreError::InvalidDocument(
                    "Invalid profile settings".into(),
                ));
            }
        }
        Ok(())
    }

    /// Missing files use defaults. Malformed files return an error and are not
    /// silently overwritten, so the application can report and preserve them.
    pub fn load(path: impl AsRef<Path>) -> Result<Self> {
        let path = path.as_ref();
        match std::fs::read(path) {
            Ok(bytes) => {
                let settings: Self = serde_json::from_slice(&bytes)?;
                settings.validate()?;
                Ok(settings)
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                let mut settings = Self::default();
                if let Ok(bytes) = std::fs::read(path.with_file_name("recent.json"))
                    && let Ok(paths) = serde_json::from_slice::<Vec<PathBuf>>(&bytes)
                {
                    for path in paths.into_iter().rev() {
                        settings.add_recent(path);
                    }
                }
                Ok(settings)
            }
            Err(error) => Err(error.into()),
        }
    }

    pub fn save(&self, path: impl AsRef<Path>) -> Result<()> {
        self.validate()?;
        let path = path.as_ref();
        if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
            std::fs::create_dir_all(parent)?;
        }
        atomic_write(path, &serde_json::to_vec_pretty(self)?)
    }

    pub fn add_recent(&mut self, path: PathBuf) {
        self.recent_files.retain(|old| old != &path);
        self.recent_files.insert(0, path);
        self.recent_files.truncate(20);
    }

    pub fn config_path() -> PathBuf {
        let directory = if cfg!(target_os = "windows") {
            std::env::var_os("APPDATA").map(PathBuf::from)
        } else if cfg!(target_os = "macos") {
            std::env::var_os("HOME").map(|p| PathBuf::from(p).join("Library/Application Support"))
        } else {
            std::env::var_os("XDG_CONFIG_HOME")
                .map(PathBuf::from)
                .or_else(|| std::env::var_os("HOME").map(|p| PathBuf::from(p).join(".config")))
        };
        directory
            .unwrap_or_else(|| PathBuf::from("."))
            .join("N1cePDF")
            .join("settings.json")
    }
}
