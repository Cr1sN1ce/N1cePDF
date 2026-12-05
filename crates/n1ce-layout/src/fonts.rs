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

pub fn font_data(key: &str) -> Option<&'static [u8]> {
    FACES
        .iter()
        .find(|(name, _)| *name == key)
        .map(|(_, bytes)| *bytes)
}

/// Deterministic substitution uses the same actual font bytes in UI and PDF.
pub fn resolve_font_key(style: &TextStyle) -> String {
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
}
