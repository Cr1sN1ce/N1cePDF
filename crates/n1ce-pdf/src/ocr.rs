use crate::{ImportOptions, PdfError, Result};
use image::{DynamicImage, ImageFormat};
use n1ce_core::{Document, Inline, Paragraph, Rect, TextRun, TextStyle};
use std::{
    collections::BTreeMap,
    fs::File,
    path::PathBuf,
    process::{Command, Stdio},
    time::{Duration, Instant},
};

fn executable(options: &ImportOptions) -> PathBuf {
    if let Some(path) = &options.tesseract {
        return path.clone();
    }
    if let Some(path) = std::env::var_os("N1CEPDF_TESSERACT") {
        return path.into();
    }
    let name = if cfg!(windows) {
        "tesseract.exe"
    } else {
        "tesseract"
    };
    if let Ok(path) = std::env::current_exe()
        && let Some(dir) = path.parent()
    {
        for candidate in [
            dir.join("runtime/ocr").join(name),
            dir.join("runtime/tesseract").join(name),
            dir.join(name),
        ] {
            if candidate.is_file() {
                return candidate;
            }
        }
    }
    name.into()
}

fn command(options: &ImportOptions) -> Command {
    let program = executable(options);
    let mut command = Command::new(&program);
    if let Some(dir) = &options.tessdata {
        command.env("TESSDATA_PREFIX", dir);
    } else if let Some(dir) = program.parent()
        && dir.join("tessdata").is_dir()
    {
        command.env("TESSDATA_PREFIX", dir.join("tessdata"));
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    command
}

pub fn discover_ocr_languages(options: &ImportOptions) -> Result<Vec<String>> {
    let output=command(options).arg("--list-langs").output().map_err(|e|PdfError::Ocr(format!("Tesseract is unavailable ({e}). Install its local runtime/language pack or set N1CEPDF_TESSERACT.")))?;
    if !output.status.success() {
        return Err(PdfError::Ocr(
            String::from_utf8_lossy(&output.stderr).trim().to_owned(),
        ));
    }
    let languages = String::from_utf8_lossy(&output.stdout)
        .lines()
        .map(str::trim)
        .filter(|line| {
            !line.is_empty()
                && line.len() < 64
                && line
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '/' || c == '-')
        })
        .map(str::to_owned)
        .collect();
    Ok(languages)
}

pub(crate) fn recognize(
    image: &DynamicImage,
    options: &ImportOptions,
    bounds: Rect,
    page_index: usize,
    document: &mut Document,
) -> Result<Vec<Paragraph>> {
    if options.languages.is_empty()
        || options.languages.iter().any(|s| {
            s.is_empty()
                || !s
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '/' || c == '-')
        })
    {
        return Err(PdfError::Ocr(
            "Select valid installed OCR language packs".into(),
        ));
    }
    let temporary = tempfile::tempdir()?;
    let input = temporary.path().join("page.png");
    let output = temporary.path().join("result.tsv");
    let errors = temporary.path().join("tesseract.log");
    image.save_with_format(&input, ImageFormat::Png)?;
    let mut child=command(options).arg(&input).arg("stdout").arg("-l").arg(options.languages.join("+"))
        .arg("--psm").arg("3").arg("tsv")
        .stdout(Stdio::from(File::create(&output)?)).stderr(Stdio::from(File::create(&errors)?))
        .spawn().map_err(|e|PdfError::Ocr(format!("Tesseract is unavailable ({e}). Install its local runtime/language packs or set N1CEPDF_TESSERACT.")))?;
    let start = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait()? {
            break status;
        }
        if start.elapsed() > Duration::from_secs(120) {
            let _ = child.kill();
            let _ = child.wait();
            return Err(PdfError::Ocr(
                "Recognition exceeded the two-minute page limit; source image retained".into(),
            ));
        }
        std::thread::sleep(Duration::from_millis(30));
    };
    if !status.success() {
        return Err(PdfError::Ocr(
            std::fs::read_to_string(errors)?.trim().to_owned(),
        ));
    }
    let tsv = std::fs::read_to_string(output)?;
    parse_tsv(
        &tsv,
        image.width(),
        image.height(),
        bounds,
        page_index,
        document,
    )
}

#[derive(Debug)]
struct Word {
    text: String,
    line: usize,
    bounds: Rect,
    confidence: f32,
}

fn parse_tsv(
    tsv: &str,
    pixel_width: u32,
    pixel_height: u32,
    bounds: Rect,
    page_index: usize,
    document: &mut Document,
) -> Result<Vec<Paragraph>> {
    if pixel_width == 0 || pixel_height == 0 {
        return Err(PdfError::Ocr("Empty OCR image".into()));
    }
    let sx = bounds.width / pixel_width as f32;
    let sy = bounds.height / pixel_height as f32;
    let mut groups: BTreeMap<(usize, usize), Vec<Word>> = BTreeMap::new();
    for row in tsv.lines().skip(1) {
        let fields: Vec<_> = row.splitn(12, '\t').collect();
        if fields.len() != 12 || fields[0] != "5" || fields[11].trim().is_empty() {
            continue;
        }
        let integer = |i: usize| fields[i].parse::<usize>().ok();
        let number = |i: usize| fields[i].parse::<f32>().ok();
        let Some((block, paragraph, line)) = integer(2)
            .zip(integer(3))
            .zip(integer(4))
            .map(|((b, p), l)| (b, p, l))
        else {
            continue;
        };
        let Some((x, y, width, height, confidence)) = number(6)
            .zip(number(7))
            .zip(number(8))
            .zip(number(9))
            .zip(number(10))
            .map(|((((x, y), w), h), c)| (x, y, w, h, c))
        else {
            continue;
        };
        if ![x, y, width, height, confidence]
            .iter()
            .all(|x| x.is_finite())
            || width <= 0.0
            || height <= 0.0
            || confidence < 0.0
        {
            continue;
        }
        groups.entry((block, paragraph)).or_default().push(Word {
            text: fields[11].to_owned(),
            line,
            bounds: Rect {
                x: bounds.x + x * sx,
                y: bounds.y + y * sy,
                width: width * sx,
                height: height * sy,
            },
            confidence,
        });
    }
    let mut result = Vec::new();
    let mut low_confidence = 0;
    for words in groups.values() {
        let mut text = String::new();
        let mut rect = words[0].bounds;
        let mut size = 0.0_f32;
        let mut last_line = words[0].line;
        for word in words {
            if !text.is_empty() {
                text.push(' ');
            }
            text.push_str(&word.text);
            last_line = word.line.max(last_line);
            let x = rect.x.min(word.bounds.x);
            let y = rect.y.min(word.bounds.y);
            rect = Rect {
                x,
                y,
                width: (rect.x + rect.width).max(word.bounds.x + word.bounds.width) - x,
                height: (rect.y + rect.height).max(word.bounds.y + word.bounds.height) - y,
            };
            size += word.bounds.height * 0.85;
            if word.confidence < 60.0 {
                low_confidence += 1;
            }
        }
        let _ = last_line;
        let style = TextStyle {
            size: (size / words.len() as f32).clamp(6.0, 96.0),
            ..Default::default()
        };
        result.push(Paragraph {
            id: document.alloc_id(),
            runs: vec![Inline::Text(TextRun { text, style })],
            source_page: Some(page_index),
            source_bounds: Some(rect),
            ..Default::default()
        });
    }
    if low_confidence > 0 {
        document.import_report.warnings.push(format!(
            "Page {}: {low_confidence} OCR words have low confidence; review before export.",
            page_index + 1
        ));
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tsv_becomes_editable_paragraphs_with_unicode_and_geometry() {
        let tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n5\t1\t1\t1\t1\t1\t20\t30\t100\t24\t96.5\tПривет\n5\t1\t1\t1\t1\t2\t130\t30\t100\t24\t80\tlume\n5\t1\t2\t1\t1\t1\t20\t90\t100\t24\t90\tSecond\n";
        let mut document = Document::new();
        let paragraphs = parse_tsv(
            tsv,
            600,
            800,
            Rect {
                x: 0.0,
                y: 0.0,
                width: 300.0,
                height: 400.0,
            },
            2,
            &mut document,
        )
        .unwrap();
        assert_eq!(paragraphs.len(), 2);
        assert_eq!(paragraphs[0].text(), "Привет lume");
        assert_eq!(paragraphs[0].source_page, Some(2));
        assert_eq!(paragraphs[0].source_bounds.unwrap().x, 10.0);
    }
}
