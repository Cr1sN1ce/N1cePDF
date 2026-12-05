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
    key: String,
    family: String,
    bytes: Vec<u8>,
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
                if let Ok(bytes) = std::fs::read(p) {
                    resolver.register(bytes);
                }
            }
        }
        resolver
    }

    fn register(&mut self, bytes: Vec<u8>) {
        use ttf_parser::{Face, Permissions, name_id};
        let Ok(face) = Face::parse(&bytes, 0) else {
            return;
        };
        if face.is_variable()
            || !face.is_outline_embedding_allowed()
            || !face.is_subsetting_allowed()
            || !matches!(
                face.permissions(),
                Some(Permissions::Installable | Permissions::Editable)
            )
        {
            return;
        }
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
        self.faces
            .insert(key.clone(), InstalledFace { key, family, bytes });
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
        .or_else(|| resolver().faces.get(key).map(|f| f.bytes.as_slice()))
}

/// Deterministic substitution uses the same actual font bytes in UI and PDF.
pub fn resolve_font_key(style: &TextStyle) -> String {
    if let Some(key) =
        resolver()
            .names
            .get(&(normalized(&style.font_family), style.bold, style.italic))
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
    for f in resolver().faces.values() {
        fonts
            .font_data
            .insert(f.key.clone(), FontData::from_static(&f.bytes).into());
        fonts.families.insert(
            FontFamily::Name(f.key.clone().into()),
            vec![f.key.clone(), "DejaVuSans".to_owned()],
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
}
