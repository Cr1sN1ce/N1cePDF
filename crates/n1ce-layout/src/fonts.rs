use egui::{FontData, FontDefinitions, FontFamily};
use n1ce_core::TextStyle;

const FACES: &[(&str, &[u8])] = &[
    (
        "DejaVuSans",
        include_bytes!("../../../assets/fonts/DejaVuSans.ttf"),
    ),
    (
        "DejaVuSans-Bold",
        include_bytes!("../../../assets/fonts/DejaVuSans-Bold.ttf"),
    ),
    (
        "DejaVuSans-Oblique",
        include_bytes!("../../../assets/fonts/DejaVuSans-Oblique.ttf"),
    ),
    (
        "DejaVuSans-BoldOblique",
        include_bytes!("../../../assets/fonts/DejaVuSans-BoldOblique.ttf"),
    ),
    (
        "DejaVuSerif",
        include_bytes!("../../../assets/fonts/DejaVuSerif.ttf"),
    ),
    (
        "DejaVuSerif-Bold",
        include_bytes!("../../../assets/fonts/DejaVuSerif-Bold.ttf"),
    ),
    (
        "DejaVuSerif-Italic",
        include_bytes!("../../../assets/fonts/DejaVuSerif-Italic.ttf"),
    ),
    (
        "DejaVuSerif-BoldItalic",
        include_bytes!("../../../assets/fonts/DejaVuSerif-BoldItalic.ttf"),
    ),
    (
        "DejaVuSansMono",
        include_bytes!("../../../assets/fonts/DejaVuSansMono.ttf"),
    ),
    (
        "DejaVuSansMono-Bold",
        include_bytes!("../../../assets/fonts/DejaVuSansMono-Bold.ttf"),
    ),
    (
        "DejaVuSansMono-Oblique",
        include_bytes!("../../../assets/fonts/DejaVuSansMono-Oblique.ttf"),
    ),
    (
        "DejaVuSansMono-BoldOblique",
        include_bytes!("../../../assets/fonts/DejaVuSansMono-BoldOblique.ttf"),
    ),
];

struct InstalledFace {
    family: String,
    path: std::path::PathBuf,
    bytes: std::sync::OnceLock<Option<Vec<u8>>>,
    face: std::sync::OnceLock<Option<ttf_parser::Face<'static>>>,
}

#[derive(Default)]
struct FontResolver {
    faces: std::collections::BTreeMap<String, InstalledFace>,
    names: std::collections::HashMap<(String, bool, bool), String>,
}

fn normalized(name: &str) -> String {
    name.chars()
        .filter(|c| c.is_alphanumeric())
        .flat_map(char::to_lowercase)
        .collect()
}

impl FontResolver {
    fn discover() -> Self {
        let mut resolver = Self::default();
        let dirs = [
            std::env::var_os("WINDIR").map(|p| std::path::PathBuf::from(p).join("Fonts")),
            std::env::var_os("LOCALAPPDATA")
                .map(|p| std::path::PathBuf::from(p).join("Microsoft/Windows/Fonts")),
        ];
        for dir in dirs.into_iter().flatten() {
            let Ok(entries) = std::fs::read_dir(dir) else {
                continue;
            };
            let mut paths: Vec<_> = entries.flatten().map(|e| e.path()).collect();
            paths.sort();
            for p in paths {
                if !p
                    .extension()
                    .is_some_and(|s| s.eq_ignore_ascii_case("ttf") || s.eq_ignore_ascii_case("otf"))
                {
                    continue;
                }
                if let Ok(bytes) = std::fs::read(&p) {
                    resolver.register(p, &bytes);
                }
            }
        }
        resolver
    }

    fn register(&mut self, path: std::path::PathBuf, bytes: &[u8]) {
        use ttf_parser::name_id;
        let Some(face) = editable_face(bytes) else {
            return;
        };
        let name = |id| {
            face.names()
                .into_iter()
                .filter(|n| n.name_id == id)
                .filter_map(|n| n.to_string())
                .find(|s| !s.is_empty())
        };
        let Some(family) = name(name_id::FAMILY) else {
            return;
        };
        let Some(ps) = name(name_id::POST_SCRIPT_NAME) else {
            return;
        };
        let key = format!("system:{ps}");
        let bold = face.is_bold() || face.weight().to_number() >= 600;
        let italic = face.is_italic() || face.is_oblique();
        for alias in [Some(family.clone()), Some(ps), name(name_id::FULL_NAME)]
            .into_iter()
            .flatten()
        {
            self.names
                .insert((normalized(&alias), bold, italic), key.clone());
        }
        self.faces.insert(
            key.clone(),
            InstalledFace {
                family,
                path,
                bytes: Default::default(),
                face: Default::default(),
            },
        );
    }
}

fn editable_face(bytes: &[u8]) -> Option<ttf_parser::Face<'_>> {
    use ttf_parser::{Face, Permissions};
    let face = Face::parse(bytes, 0).ok()?;
    (!face.is_variable()
        && face.is_outline_embedding_allowed()
        && face.is_subsetting_allowed()
        && matches!(
            face.permissions(),
            Some(Permissions::Installable | Permissions::Editable)
        ))
    .then_some(face)
}

impl InstalledFace {
    fn bytes(&self) -> Option<&[u8]> {
        self.bytes
            .get_or_init(|| {
                let bytes = std::fs::read(&self.path).ok()?;
                editable_face(&bytes)?;
                Some(bytes)
            })
            .as_deref()
    }
}

fn resolver() -> &'static FontResolver {
    static FONTS: std::sync::OnceLock<FontResolver> = std::sync::OnceLock::new();
    FONTS.get_or_init(FontResolver::discover)
}

pub fn font_families() -> Vec<&'static str> {
    let mut families =
        std::collections::BTreeSet::from(["DejaVu Sans", "DejaVu Serif", "DejaVu Sans Mono"]);
    families.extend(resolver().faces.values().map(|f| f.family.as_str()));
    families.into_iter().collect()
}

pub fn font_data(key: &str) -> Option<&'static [u8]> {
    FACES
        .iter()
        .find(|(name, _)| *name == key)
        .map(|(_, bytes)| *bytes)
        .or_else(|| resolver().faces.get(key).and_then(InstalledFace::bytes))
}

/// Deterministic substitution uses the same actual font bytes in UI and PDF.
pub fn resolve_font_key(style: &TextStyle) -> String {
    resolve_for_char(style, None)
}

pub(crate) fn resolve_for_char(style: &TextStyle, ch: Option<char>) -> String {
    if let Some(key) =
        resolver()
            .names
            .get(&(normalized(&style.font_family), style.bold, style.italic))
        && let Some(record) = resolver().faces.get(key)
        && let Some(face) = record.face.get_or_init(|| editable_face(record.bytes()?))
        && ch.is_none_or(|c| c.is_control() || face.glyph_index(c).is_some())
    {
        return key.clone();
    }
    let family = style.font_family.to_ascii_lowercase();
    let base =
        if family.contains("mono") || family.contains("courier") || family.contains("consolas") {
            "DejaVuSansMono"
        } else if family.contains("serif") && !family.contains("sans")
            || family.contains("times")
            || family.contains("georgia")
        {
            "DejaVuSerif"
        } else {
            "DejaVuSans"
        };
    let italic = if base == "DejaVuSerif" {
        "Italic"
    } else {
        "Oblique"
    };
    match (style.bold, style.italic) {
        (true, true) => format!("{base}-Bold{italic}"),
        (true, false) => format!("{base}-Bold"),
        (false, true) => format!("{base}-{italic}"),
        (false, false) => base.to_owned(),
    }
}

pub fn install_fonts(ctx: &egui::Context) {
    let mut fonts = FontDefinitions::default();
    for &(name, bytes) in FACES {
        fonts
            .font_data
            .insert(name.to_owned(), FontData::from_static(bytes).into());
        fonts.families.insert(
            FontFamily::Name(name.into()),
            vec![name.to_owned(), "DejaVuSans".to_owned()],
        );
    }
    fonts
        .families
        .entry(FontFamily::Proportional)
        .or_default()
        .insert(0, "DejaVuSans".to_owned());
    fonts
        .families
        .entry(FontFamily::Monospace)
        .or_default()
        .insert(0, "DejaVuSansMono".to_owned());
    ctx.set_fonts(fonts);
    ctx.add_font_provider(std::sync::Arc::new(InstalledProvider));
}

struct InstalledProvider;
impl egui::epaint::text::FontProvider for InstalledProvider {
    fn fonts_for_family(&self, family: &FontFamily) -> Vec<egui::epaint::text::FontInsert> {
        let FontFamily::Name(key) = family else {
            return Vec::new();
        };
        if !key.starts_with("system:") {
            return Vec::new();
        }
        font_data(key)
            .map(|bytes| egui::epaint::text::FontInsert {
                name: key.to_string(),
                data: FontData::from_static(bytes),
                families: Vec::new(),
            })
            .into_iter()
            .collect()
    }
}
