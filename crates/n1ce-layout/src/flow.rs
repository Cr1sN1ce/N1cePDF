use std::{collections::HashSet, sync::Arc};

use egui::epaint::text::PlacedRow;
use egui::text::{LayoutJob, TextWrapping};
use egui::{Color32, FontFamily, FontId, Galley, Pos2, Rect, Stroke, TextFormat, Vec2, pos2, vec2};
use egui_richedit::ParagraphJob;
use n1ce_core::{
    Alignment, Document, ImagePlacement, ImageRef, Inline, PageSettings, Paragraph, TextStyle,
};

use crate::{
    CANVAS_MARGIN, LaidParagraph, LayoutPage, LayoutPlan, PAGE_GAP, PlacedImage, PlacedText,
    fonts::resolve_for_char,
};

const IMAGE_GAP: f32 = 9.0;

fn rotated_extent(size: Vec2, degrees: f32) -> Vec2 {
    let angle = degrees.to_radians();
    vec2(
        size.x * angle.cos().abs() + size.y * angle.sin().abs(),
        size.x * angle.sin().abs() + size.y * angle.cos().abs(),
    )
}

fn fitted_size(image: &ImageRef, settings: &PageSettings) -> Vec2 {
    let original = vec2(image.width, image.height);
    let extent = rotated_extent(original, image.rotation);
    let scale = (settings.content_width() / extent.x)
        .min(settings.content_height() / extent.y)
        .min(1.0);
    original * scale
}

#[derive(Clone)]
struct DrawChar {
    shown: char,
    style: TextStyle,
    image: Option<ImageRef>,
    offset: usize,
    model_len: usize,
}

struct Obstacle {
    page: usize,
    rect: Rect,
    left: bool,
}

struct Flow {
    plan: LayoutPlan,
    settings: PageSettings,
    y: f32,
    obstacles: Vec<Obstacle>,
    placed: HashSet<u64>,
}

impl Flow {
    fn new(settings: PageSettings) -> Self {
        let mut flow = Self {
            plan: LayoutPlan::default(),
            settings,
            y: 0.0,
            obstacles: Vec::new(),
            placed: HashSet::new(),
        };
        flow.new_page();
        flow
    }

    fn page(&self) -> &LayoutPage {
        self.plan.pages.last().expect("one page is always present")
    }

    fn content(&self) -> Rect {
        let p = self.page();
        Rect::from_min_max(
            p.rect.min + vec2(p.settings.margin_left, p.settings.margin_top),
            p.rect.max - vec2(p.settings.margin_right, p.settings.margin_bottom),
        )
    }

    fn new_page(&mut self) {
        let top = self
            .plan
            .pages
            .last()
            .map_or(CANVAS_MARGIN, |p| p.rect.bottom() + PAGE_GAP);
        let page = LayoutPage {
            index: self.plan.pages.len(),
            rect: Rect::from_min_size(
                pos2(CANVAS_MARGIN, top),
                vec2(self.settings.width, self.settings.height),
            ),
            settings: self.settings.clone(),
        };
        self.y = page.rect.top() + page.settings.margin_top;
        self.plan.pages.push(page);
    }

    fn has_content(&self) -> bool {
        self.y > self.content().top() + 0.1
            || self.plan.images.iter().any(|i| i.page == self.page().index)
    }

    fn ensure_space(&mut self, height: f32) {
        if self.y + height > self.content().bottom() + 0.1 && self.y > self.content().top() + 0.1 {
            self.new_page();
        }
    }

    fn line_area(
        &self,
        paragraph: &Paragraph,
        height: f32,
        first: bool,
    ) -> (f32, f32, Option<f32>) {
        let content = self.content();
        let mut left = content.left() + paragraph.style.indent_left;
        let mut right = content.right() - paragraph.style.indent_right;
        let mut unblock: Option<f32> = None;
        for obstacle in &self.obstacles {
            if obstacle.page == self.page().index
                && obstacle.rect.top() < self.y + height
                && obstacle.rect.bottom() > self.y
            {
                if obstacle.left {
                    left = left.max(obstacle.rect.right() + IMAGE_GAP);
                } else {
                    right = right.min(obstacle.rect.left() - IMAGE_GAP);
                }
                unblock = Some(unblock.map_or(obstacle.rect.bottom() + IMAGE_GAP, |y| {
                    y.min(obstacle.rect.bottom() + IMAGE_GAP)
                }));
            }
        }
        if first {
            left += paragraph.style.first_line_indent;
        }
        (left, right, unblock)
    }

    fn fitted_image(&mut self, image: &ImageRef) -> Vec2 {
        let size = fitted_size(image, &self.settings);
        if size.x < image.width * 0.999 {
            let warning = format!(
                "Изображение {} уменьшено до области страницы; исходный размер сохранён в проекте.",
                image.id
            );
            if !self.plan.warnings.contains(&warning) {
                self.plan.warnings.push(warning);
            }
        }
        size
    }

    fn add_floating(&mut self, paragraph: u64, item: &DrawChar) {
        let image = item.image.as_ref().expect("image atom");
        if !self.placed.insert(image.id) {
            return;
        }
        let size = self.fitted_image(image);
        let extent = rotated_extent(size, image.rotation);
        self.ensure_space(extent.y);
        let bounds = loop {
            let content = self.content();
            let x = match image.placement {
                ImagePlacement::WrapLeft => content.left(),
                ImagePlacement::WrapRight => content.right() - extent.x,
                _ => content.left() + (content.width() - extent.x) * 0.5,
            };
            let candidate = Rect::from_min_size(pos2(x, self.y), extent);
            let collision = if matches!(
                image.placement,
                ImagePlacement::WrapLeft | ImagePlacement::WrapRight
            ) {
                self.obstacles
                    .iter()
                    .filter(|o| o.page == self.page().index && o.rect.intersects(candidate))
                    .map(|o| o.rect.bottom() + IMAGE_GAP)
                    .max_by(f32::total_cmp)
            } else {
                None
            };
            if let Some(bottom) = collision {
                self.y = bottom;
                self.ensure_space(extent.y);
            } else {
                break candidate;
            }
        };
        if matches!(
            image.placement,
            ImagePlacement::WrapLeft | ImagePlacement::WrapRight
        ) {
            self.obstacles.push(Obstacle {
                page: self.page().index,
                rect: bounds,
                left: image.placement == ImagePlacement::WrapLeft,
            });
        }
        self.plan.images.push(PlacedImage {
            page: self.page().index,
            image_id: image.id,
            paragraph,
            offset: item.offset,
            asset_id: image.asset_id.clone(),
            rect: Rect::from_center_size(bounds.center(), size),
            rotation: image.rotation,
            placement: image.placement,
        });
    }
}

fn flatten(paragraph: &Paragraph) -> Vec<DrawChar> {
    let mut chars = Vec::new();
    let mut offset = 0;
    let mut last_style = TextStyle::default();
    for inline in &paragraph.runs {
        match inline {
            Inline::Text(run) => {
                last_style = run.style.clone();
                for ch in run.text.chars() {
                    chars.push(DrawChar {
                        shown: ch,
                        style: run.style.clone(),
                        image: None,
                        offset,
                        model_len: 1,
                    });
                    offset += 1;
                }
            }
            Inline::Image(image) => {
                chars.push(DrawChar {
                    shown: if floating(image) { '\u{200b}' } else { ' ' },
                    style: last_style.clone(),
                    image: Some(image.clone()),
                    offset,
                    model_len: 1,
                });
                offset += 1;
            }
        }
    }
    if chars.is_empty() {
        chars.push(DrawChar {
            shown: ' ',
            style: last_style,
            image: None,
            offset: 0,
            model_len: 0,
        });
    }
    chars
}

fn format_for(
    ctx: &egui::Context,
    item: &DrawChar,
    settings: &PageSettings,
    paragraph: &Paragraph,
) -> TextFormat {
    let s = &item.style;
    let color = Color32::from_rgba_unmultiplied(s.color[0], s.color[1], s.color[2], s.color[3]);
    let mut format = TextFormat {
        font_id: FontId::new(
            s.size,
            FontFamily::Name(resolve_for_char(s, Some(item.shown)).into()),
        ),
        color,
        line_height: Some(s.size * paragraph.style.line_height),
        underline: if s.underline || s.link.is_some() {
            Stroke::new((s.size / 16.0).max(0.5), color)
        } else {
            Stroke::NONE
        },
        strikethrough: if s.strike {
            Stroke::new((s.size / 16.0).max(0.5), color)
        } else {
            Stroke::NONE
        },
        ..Default::default()
    };
    if let Some(image) = &item.image {
        let extent = rotated_extent(fitted_size(image, settings), image.rotation);
        let width = match image.placement {
            ImagePlacement::Inline => extent.x,
            ImagePlacement::Block => (settings.content_width()
                - paragraph.style.indent_left
                - paragraph.style.indent_right)
                .max(1.0),
            _ => 0.0,
        };
        let height = if matches!(
            image.placement,
            ImagePlacement::Inline | ImagePlacement::Block
        ) {
            extent.y + 2.0
        } else {
            1.0
        };
        let space_width = ctx.fonts_mut(|f| f.glyph_width(&format.font_id, ' '));
        // One invisible atom reserves the image's exact advance. Letter
        // spacing is only inserted BETWEEN clusters by egui and cannot reserve
        // width for a single atom; size the space glyph instead, with an
        // independent explicit line height. Floating atoms use a zero-width
        // glyph and the exclusion rectangles, never padding text.
        if width > 0.0 {
            format.font_id.size *= width / space_width.max(0.01);
        }
        format.extra_letter_spacing = 0.0;
        format.line_height = Some(height);
        format.color = Color32::TRANSPARENT;
        format.underline = Stroke::NONE;
        format.strikethrough = Stroke::NONE;
    }
    format
}

fn full_job(
    ctx: &egui::Context,
    chars: &[DrawChar],
    settings: &PageSettings,
    paragraph: &Paragraph,
) -> ParagraphJob {
    let mut job = ParagraphJob::new(LayoutJob {
        keep_trailing_whitespace: true,
        ..Default::default()
    });
    for item in chars {
        let format = format_for(ctx, item, settings, paragraph);
        if item.image.is_some() || item.model_len == 0 {
            job.atom(&item.shown.to_string(), item.model_len, format);
        } else {
            job.text(&item.shown.to_string(), format);
        }
    }
    job
}

fn remaining_job(
    ctx: &egui::Context,
    chars: &[DrawChar],
    settings: &PageSettings,
    paragraph: &Paragraph,
    width: f32,
) -> LayoutJob {
    let mut job = LayoutJob {
        wrap: TextWrapping {
            max_width: width.max(1.0),
            ..Default::default()
        },
        justify: paragraph.style.alignment == Alignment::Justified,
        keep_trailing_whitespace: true,
        ..Default::default()
    };
    for item in chars {
        job.append(
            &item.shown.to_string(),
            0.0,
            format_for(ctx, item, settings, paragraph),
        );
    }
    job
}

fn floating(image: &ImageRef) -> bool {
    matches!(
        image.placement,
        ImagePlacement::WrapLeft
            | ImagePlacement::WrapRight
            | ImagePlacement::BehindText
            | ImagePlacement::InFront
    )
}

fn export_row(
    flow: &mut Flow,
    page_index: usize,
    row: &PlacedRow,
    chars: &[DrawChar],
    paragraph: u64,
) {
    let page = flow.plan.pages[page_index].clone();
    let mut pending: Option<PlacedText> = None;
    let mut last_end = 0.0;
    for (glyph, item) in row.glyphs.iter().zip(chars) {
        if let Some(image) = &item.image {
            if let Some(text) = pending.take() {
                flow.plan.text.push(text);
            }
            if !floating(image) && flow.placed.insert(image.id) {
                let size = flow.fitted_image(image);
                let extent = rotated_extent(size, image.rotation);
                let mut x = row.pos.x + glyph.pos.x;
                if image.placement == ImagePlacement::Block {
                    x += (glyph.advance_width - extent.x).max(0.0) * 0.5;
                }
                let center = pos2(x + extent.x * 0.5, row.pos.y + row.size.y - extent.y * 0.5);
                let rect = Rect::from_center_size(center, size);
                flow.plan.images.push(PlacedImage {
                    page: page.index,
                    image_id: image.id,
                    paragraph,
                    offset: item.offset,
                    asset_id: image.asset_id.clone(),
                    rect,
                    rotation: image.rotation,
                    placement: image.placement,
                });
            }
            continue;
        }
        if item.model_len == 0 || matches!(item.shown, '\r' | '\n') {
            continue;
        }
        let x = row.pos.x + glyph.pos.x - page.rect.left();
        let baseline = row.pos.y + glyph.pos.y - page.rect.top();
        let key = resolve_for_char(&item.style, Some(item.shown));
        // Shaping can overlap the positions of multiple logical characters
        // (fi/fl ligatures, combining marks). Never split such a cluster just
        // because glyph advances overlap or are pixel-rounded. A geometry gap
        // only starts a new run after whitespace, preserving justified words.
        let can_append = pending.as_ref().is_some_and(|s| {
            s.style == item.style
                && s.font_key == key
                && (s.baseline - baseline).abs() < 0.1
                && ((last_end - x).abs() < 0.15
                    || !s.text.chars().last().is_some_and(char::is_whitespace))
        });
        if !can_append {
            if let Some(text) = pending.take() {
                flow.plan.text.push(text);
            }
            pending = Some(PlacedText {
                page: page.index,
                x,
                baseline,
                width: 0.0,
                text: String::new(),
                style: item.style.clone(),
                font_key: key,
            });
        }
        if let Some(text) = &mut pending {
            text.text
                .push(if item.shown == '\t' { ' ' } else { item.shown });
            text.width = x + glyph.advance_width - text.x;
        }
        last_end = x + glyph.advance_width;
    }
    if let Some(text) = pending {
        flow.plan.text.push(text);
    }
}

fn finish_galley(mut galley: Galley, mut rows: Vec<PlacedRow>, width: f32) -> (Arc<Galley>, Pos2) {
    let top = rows.first().map_or(0.0, |row| row.pos.y);
    let origin = pos2(0.0, top);
    let mut rect = Rect::from_min_size(Pos2::ZERO, vec2(width, 1.0));
    let mut mesh_bounds = Rect::NOTHING;
    for row in &mut rows {
        row.pos.y -= top;
        rect = rect.union(row.rect());
        mesh_bounds = mesh_bounds.union(row.row.visuals.mesh_bounds.translate(row.pos.to_vec2()));
    }
    galley.num_vertices = rows.iter().map(|r| r.visuals.mesh.vertices.len()).sum();
    galley.num_indices = rows.iter().map(|r| r.visuals.mesh.indices.len()).sum();
    galley.rows = rows;
    galley.rect = rect;
    galley.mesh_bounds = mesh_bounds;
    galley.elided = false;
    (Arc::new(galley), origin)
}

struct MeasuredCell {
    cell: n1ce_core::TableCell,
    chars: Vec<DrawChar>,
    galley: Arc<Galley>,
    map: egui_richedit::OffsetMap,
}

fn layout_table(
    ctx: &egui::Context,
    document: &Document,
    table: &n1ce_core::Table,
    flow: &mut Flow,
) {
    const PAD: f32 = 4.0;
    let content = flow.settings.content_width();
    let mut columns = vec![0.0];
    for weight in &table.columns {
        columns.push(columns.last().unwrap() + weight * content);
    }
    let mut cells = Vec::new();
    let mut heights = vec![22.0_f32; table.rows];
    for cell in &table.cells {
        let paragraph = document.paragraph(cell.paragraph).expect("validated cell");
        let outer_width = columns[cell.column + cell.column_span] - columns[cell.column];
        let width = (outer_width - PAD * 2.0).max(1.0);
        let settings = PageSettings {
            width,
            height: (flow.settings.content_height() - 2.0 * PAD).max(1.0),
            margin_left: 0.0,
            margin_right: 0.0,
            margin_top: 0.0,
            margin_bottom: 0.0,
        };
        let mut chars = flatten(paragraph);
        for item in &mut chars {
            if let Some(image) = &mut item.image {
                let size = fitted_size(image, &settings);
                image.width = size.x;
                image.height = size.y;
                image.placement = ImagePlacement::Inline;
                item.shown = ' ';
            }
        }
        let (_, map) = full_job(ctx, &chars, &settings, paragraph).into_parts();
        let job = remaining_job(ctx, &chars, &settings, paragraph, width);
        let galley = ctx.fonts_mut(|f| f.layout_job(job));
        let range = cell.row..cell.row + cell.row_span;
        let available: f32 = heights[range.clone()].iter().sum();
        if galley.size().y + 2.0 * PAD > available {
            heights[range.end - 1] += galley.size().y + 2.0 * PAD - available;
        }
        cells.push(MeasuredCell {
            cell: cell.clone(),
            chars,
            galley,
            map,
        });
    }
    let mut edges = vec![0.0];
    for height in heights {
        edges.push(edges.last().unwrap() + height);
    }
    let mut obstacles = Vec::new();
    for cell in &cells {
        let top = edges[cell.cell.row] + PAD;
        obstacles.extend(
            cell.galley
                .rows
                .iter()
                .map(|row| (top + row.pos.y, top + row.pos.y + row.size.y)),
        );
    }
    // A row span joins adjacent logical rows into one move-together group.
    let mut slices = Vec::new();
    let mut start_row = 0;
    while start_row < table.rows {
        let mut end = start_row + 1;
        loop {
            let next = table
                .cells
                .iter()
                .filter(|c| c.row >= start_row && c.row < end)
                .map(|c| c.row + c.row_span)
                .max()
                .unwrap_or(end);
            if next == end {
                break;
            }
            end = next;
        }
        let mut top = edges[start_row];
        let bottom = edges[end];
        if bottom - top > flow.content().bottom() - flow.y && flow.has_content() {
            flow.new_page();
        }
        while top < bottom - 0.01 {
            let mut cut = (top + flow.content().bottom() - flow.y).min(bottom);
            if cut < bottom - 0.01 {
                loop {
                    let next = obstacles
                        .iter()
                        .filter(|(b, t)| *b < cut - 0.01 && *t > cut + 0.01)
                        .map(|(b, _)| *b)
                        .fold(cut, f32::min);
                    if next >= cut - 0.01 || next <= top + 0.01 {
                        break;
                    }
                    cut = next;
                }
            }
            if cut <= top + 0.01 {
                flow.new_page();
                continue;
            }
            slices.push((top, cut, flow.page().index, flow.y));
            flow.y += cut - top;
            top = cut;
            if top < bottom - 0.01 {
                flow.new_page();
            }
        }
        start_row = end;
    }
    for measured in cells {
        let cell = measured.cell;
        let top = edges[cell.row];
        let bottom = edges[cell.row + cell.row_span];
        let left = flow.content().left() + columns[cell.column];
        let right = flow.content().left() + columns[cell.column + cell.column_span];
        let mut hit = Rect::NOTHING;
        for &(a, b, page, y) in &slices {
            let from = top.max(a);
            let to = bottom.min(b);
            if to > from + 0.01 {
                let rect = Rect::from_min_max(pos2(left, y + from - a), pos2(right, y + to - a));
                flow.plan.table_cells.push(crate::PlacedCell { page, rect });
                hit = hit.union(rect);
            }
        }
        let mut rows = Vec::new();
        let mut offset = 0;
        for mut row in measured.galley.rows.iter().cloned() {
            let virtual_y = top + PAD + row.pos.y;
            if let Some(&(a, _, page, y)) = slices
                .iter()
                .find(|&&(a, b, _, _)| virtual_y >= a - 0.01 && virtual_y < b - 0.01)
            {
                row.pos = pos2(left + PAD + row.pos.x, y + virtual_y - a);
                export_row(flow, page, &row, &measured.chars[offset..], cell.paragraph);
                rows.push(row.clone());
            }
            offset = (offset + row.char_count_including_newline().0).min(measured.chars.len());
        }
        for row in &mut rows {
            row.pos.x -= left;
        }
        let (galley, mut origin) = finish_galley((*measured.galley).clone(), rows, right - left);
        origin.x = left;
        flow.plan.paragraphs.push(LaidParagraph {
            id: cell.paragraph,
            galley,
            map: measured.map,
            origin,
            hit_bounds: Some(hit),
        });
    }
    flow.y += 6.0;
}

/// Calculate one shared layout. No PDF bytes are rewritten while typing.
pub fn layout_document(ctx: &egui::Context, document: &Document) -> LayoutPlan {
    let mut settings = document.page.clone();
    if settings.validate().is_err() {
        settings = PageSettings::default();
    }
    let mut flow = Flow::new(settings);
    let table_starts: std::collections::HashMap<_, _> = document
        .tables
        .iter()
        .filter_map(|t| t.cells.first().map(|cell| (cell.paragraph, t)))
        .collect();
    let table_cells: HashSet<_> = document
        .tables
        .iter()
        .flat_map(|t| &t.cells)
        .map(|c| c.paragraph)
        .collect();
    for paragraph in &document.paragraphs {
        if table_cells.contains(&paragraph.id) && !table_starts.contains_key(&paragraph.id) {
            continue;
        }
        if let Some(settings) = &paragraph.page_settings {
            if settings.validate().is_ok() {
                if flow.has_content() {
                    flow.settings = settings.clone();
                    flow.new_page();
                } else {
                    flow.settings = settings.clone();
                    let page = flow.plan.pages.last_mut().expect("page");
                    page.settings = settings.clone();
                    page.rect.set_width(settings.width);
                    page.rect.set_height(settings.height);
                    flow.y = page.rect.top() + settings.margin_top;
                }
            }
        } else if paragraph.style.page_break_before && flow.has_content() {
            flow.new_page();
        }

        if let Some(table) = table_starts.get(&paragraph.id) {
            let float_bottom = flow
                .obstacles
                .iter()
                .filter(|o| o.page == flow.page().index)
                .map(|o| o.rect.bottom())
                .fold(flow.y, f32::max);
            flow.y = float_bottom;
            layout_table(ctx, document, table, &mut flow);
            continue;
        }
        flow.y += paragraph.style.space_before;
        let chars = flatten(paragraph);
        let (full_job, map) = full_job(ctx, &chars, &flow.settings, paragraph).into_parts();
        let base_galley = ctx.fonts_mut(|f| f.layout_job(full_job));
        let mut rows = Vec::new();
        let mut start = 0;
        let mut trailing_empty = chars.last().is_some_and(|c| c.shown == '\n');
        while start < chars.len() || trailing_empty {
            let first = rows.is_empty();
            let estimated_height = chars
                .get(start)
                .map_or(15.0, |c| c.style.size * paragraph.style.line_height)
                .max(1.0);
            let mut measured_height = estimated_height;
            flow.ensure_space(estimated_height);
            let mut row_result: Option<PlacedRow> = None;
            let mut guard = 0;
            // Each repetition resolves a newly encountered float, a page break,
            // or an exclusion boundary. No fake spaces/paragraphs implement wrap.
            while row_result.is_none() {
                guard += 1;
                if guard > chars.len() + 32 {
                    flow.plan.warnings.push(format!(
                        "Абзац {}: сложное пересечение изображений; строка перенесена ниже.",
                        paragraph.id
                    ));
                    let bottom = flow
                        .obstacles
                        .iter()
                        .filter(|o| o.page == flow.page().index)
                        .map(|o| o.rect.bottom() + IMAGE_GAP)
                        .fold(flow.y, f32::max);
                    flow.y = bottom;
                    flow.ensure_space(estimated_height);
                }
                // A float belongs to the row of its logical anchor. If text
                // precedes it on a candidate row, finish that text first; the
                // image starts at the next row without inserting model text.
                let next_float = chars[start..]
                    .iter()
                    .position(|c| {
                        c.image
                            .as_ref()
                            .is_some_and(|im| floating(im) && !flow.placed.contains(&im.id))
                    })
                    .map(|i| start + i);
                if next_float == Some(start) {
                    flow.add_floating(paragraph.id, &chars[start]);
                    continue;
                }
                let end = next_float.unwrap_or(chars.len());
                let (left, right, unblock) = flow.line_area(paragraph, measured_height, first);
                if right - left < 24.0
                    && let Some(y) = unblock
                {
                    flow.y = y;
                    flow.ensure_space(estimated_height);
                    continue;
                }
                let job = remaining_job(
                    ctx,
                    &chars[start..end],
                    &flow.settings,
                    paragraph,
                    (right - left).max(1.0),
                );
                let laid = ctx.fonts_mut(|f| f.layout_job(job));
                let Some(mut row) = laid.rows.first().cloned() else {
                    break;
                };
                if row.size.x > right - left + 0.5
                    && let Some(y) = unblock
                {
                    flow.y = y;
                    flow.ensure_space(row.size.y);
                    continue;
                }
                if flow.y + row.size.y > flow.content().bottom() + 0.1
                    && flow.y > flow.content().top() + 0.1
                {
                    flow.new_page();
                    continue;
                }
                let (actual_left, actual_right, actual_unblock) =
                    flow.line_area(paragraph, row.size.y, first);
                if ((actual_left - left).abs() > 0.1 || (actual_right - right).abs() > 0.1)
                    && row.size.y > measured_height + 0.1
                {
                    measured_height = row.size.y;
                    continue;
                }
                if actual_right - actual_left < 24.0
                    && let Some(y) = actual_unblock
                {
                    flow.y = y;
                    flow.ensure_space(row.size.y);
                    continue;
                }
                let alignment = match paragraph.style.alignment {
                    Alignment::Center => ((actual_right - actual_left - row.size.x) * 0.5).max(0.0),
                    Alignment::Right => (actual_right - actual_left - row.size.x).max(0.0),
                    _ => 0.0,
                };
                row.pos = pos2(actual_left + alignment, flow.y);
                row_result = Some(row);
            }
            let Some(row) = row_result else {
                break;
            };
            let take = row
                .char_count_including_newline()
                .0
                .min(chars.len() - start);
            if row.size.y > flow.content().height() {
                flow.plan.warnings.push(format!(
                    "Абзац {}: высота строки превышает область страницы.",
                    paragraph.id
                ));
            }
            let page = flow.page().index;
            export_row(&mut flow, page, &row, &chars[start..], paragraph.id);
            flow.y = row.pos.y + row.size.y.max(1.0);
            rows.push(row);
            if take == 0 {
                trailing_empty = false;
                break;
            }
            start += take;
            if start == chars.len() && !chars.last().is_some_and(|c| c.shown == '\n') {
                trailing_empty = false;
            }
        }
        let width = flow
            .plan
            .pages
            .iter()
            .map(|p| p.rect.right())
            .fold(0.0, f32::max);
        let (galley, origin) = finish_galley((*base_galley).clone(), rows, width);
        flow.plan.paragraphs.push(LaidParagraph {
            id: paragraph.id,
            galley,
            map,
            origin,
            hit_bounds: None,
        });
        flow.y += paragraph.style.space_after;
    }
    flow.plan.size = vec2(
        flow.plan
            .pages
            .iter()
            .map(|p| p.rect.right() + CANVAS_MARGIN)
            .fold(0.0, f32::max),
        flow.plan
            .pages
            .last()
            .map_or(0.0, |p| p.rect.bottom() + CANVAS_MARGIN),
    );
    flow.plan
}

#[cfg(test)]
mod tests {
    use super::*;
    use n1ce_core::{ImageAsset, Paragraph, TextRun};

    fn layout(doc: &Document) -> LayoutPlan {
        let ctx = egui::Context::default();
        crate::install_fonts(&ctx);
        let mut result = None;
        let mut output = ctx.run_ui(egui::RawInput::default(), |ui| {
            result = Some(layout_document(ui.ctx(), doc));
        });
        output.textures_delta.clear();
        result.unwrap()
    }

    fn doc_with_image(placement: ImagePlacement) -> Document {
        let mut doc = Document::new();
        doc.page = PageSettings {
            width: 360.0,
            height: 480.0,
            margin_left: 30.0,
            margin_right: 30.0,
            margin_top: 30.0,
            margin_bottom: 30.0,
        };
        doc.assets.insert(
            "photo".into(),
            Arc::new(ImageAsset {
                name: "photo".into(),
                mime_type: "image/png".into(),
                bytes: vec![1],
                pixel_width: 10,
                pixel_height: 10,
            }),
        );
        doc.paragraphs[0].runs = vec![
            Inline::Image(ImageRef { id: 9, asset_id: "photo".into(), width: 100.0, height: 90.0, placement, ..Default::default() }),
            Inline::Text(TextRun { text: "A long paragraph with words to verify wrapping beside the picture and the return to the entire line width underneath it. ".repeat(8), style: TextStyle::default() }),
        ];
        doc
    }

    #[test]
    fn wrapping_preserves_every_character_and_reserves_picture_area() {
        for placement in [ImagePlacement::WrapLeft, ImagePlacement::WrapRight] {
            let doc = doc_with_image(placement);
            let plan = layout(&doc);
            assert_eq!(plan.images.len(), 1);
            let picture = &plan.images[0];
            let para = &plan.paragraphs[0];
            assert_eq!(
                para.galley
                    .rows
                    .iter()
                    .map(|r| r.char_count_including_newline().0)
                    .sum::<usize>(),
                para.galley.job.text.chars().count()
            );
            assert!(para.galley.rows.len() > 6);
            let mut beside = false;
            let mut below = false;
            for row in &para.galley.rows {
                let rect = row.rect().translate(para.origin.to_vec2());
                if rect.top() < picture.rect.bottom() && rect.bottom() > picture.rect.top() {
                    beside = true;
                    assert!(
                        !rect.intersects(picture.rect),
                        "{placement:?}: {rect:?} vs {:?}",
                        picture.rect
                    );
                } else if rect.top() > picture.rect.bottom() {
                    below = true;
                    assert!(rect.left() <= CANVAS_MARGIN + doc.page.margin_left + 1.0);
                    break;
                }
            }
            assert!(beside && below);
        }
    }

    #[test]
    fn inline_picture_is_one_model_character_with_reserved_size() {
        let doc = doc_with_image(ImagePlacement::Inline);
        let plan = layout(&doc);
        assert_eq!(plan.images.len(), 1);
        assert_eq!(
            plan.paragraphs[0].map.model_len(),
            doc.paragraphs[0].char_len()
        );
        assert!(plan.paragraphs[0].galley.rows[0].size.y >= 90.0);
        let image = &plan.images[0];
        let first_text = plan.text.first().unwrap();
        assert!(
            first_text.x + plan.pages[0].rect.left() >= image.rect.right() - 1.0,
            "text={first_text:?}; image={image:?}; first row={:?}",
            plan.paragraphs[0].galley.rows[0]
                .glyphs
                .iter()
                .take(3)
                .collect::<Vec<_>>()
        );
    }

    #[test]
    fn long_paragraph_flows_across_pages_without_splitting_editor_identity() {
        let mut doc = Document::new();
        doc.page.width = 300.0;
        doc.page.height = 240.0;
        doc.paragraphs[0] = Paragraph::new(
            1,
            "Один документ. Știință, текст и изображения. ".repeat(180),
        );
        let plan = layout(&doc);
        assert!(plan.pages.len() > 3);
        assert_eq!(plan.paragraphs.len(), 1);
        let p = &plan.paragraphs[0];
        assert_eq!(
            p.galley
                .rows
                .iter()
                .map(|r| r.char_count_including_newline().0)
                .sum::<usize>(),
            doc.paragraphs[0].char_len()
        );
        assert!(plan.text.iter().any(|r| r.page == 2));
        for span in &plan.text {
            let page = &plan.pages[span.page];
            assert!(span.baseline <= page.settings.height - page.settings.margin_bottom + 1.0);
        }
    }

    #[test]
    fn floating_picture_stays_on_its_anchor_row_after_prefix_edits() {
        let mut doc = doc_with_image(ImagePlacement::WrapRight);
        doc.paragraphs[0].runs.insert(
            0,
            Inline::Text(TextRun {
                text: "Text before the logical anchor. ".repeat(8),
                style: TextStyle::default(),
            }),
        );
        let first = layout(&doc);
        let assert_anchor = |plan: &LayoutPlan| {
            let picture = &plan.images[0];
            let paragraph = &plan.paragraphs[0];
            let anchor = paragraph.map.to_galley(picture.offset);
            let mut index = 0;
            let row = paragraph
                .galley
                .rows
                .iter()
                .find(|row| {
                    let end = index + row.char_count_including_newline().0;
                    let found = (index..end).contains(&anchor);
                    index = end;
                    found
                })
                .expect("image anchor has a row");
            assert!((row.pos.y + paragraph.origin.y - picture.rect.top()).abs() < 0.1);
        };
        assert_anchor(&first);
        if let Inline::Text(run) = &mut doc.paragraphs[0].runs[0] {
            run.text = "New text above. ".repeat(15) + &run.text;
        }
        let second = layout(&doc);
        assert_anchor(&second);
        assert!(second.images[0].rect.top() > first.images[0].rect.top());
    }

    #[test]
    fn rotated_inline_picture_reserves_its_visible_extent() {
        let mut doc = doc_with_image(ImagePlacement::Inline);
        if let Inline::Image(image) = &mut doc.paragraphs[0].runs[0] {
            image.width = 180.0;
            image.height = 40.0;
            image.rotation = 90.0;
        }
        let plan = layout(&doc);
        let picture = &plan.images[0];
        let bounds = Rect::from_center_size(
            picture.rect.center(),
            rotated_extent(picture.rect.size(), picture.rotation),
        );
        assert!(plan.paragraphs[0].galley.rows[0].size.y >= 180.0);
        assert!(plan.text[0].x + plan.pages[0].rect.left() >= bounds.right() - 1.0);
        assert!(bounds.top() >= plan.pages[0].rect.top() + doc.page.margin_top - 0.1);
    }

    #[test]
    fn floating_images_do_not_overlap_each_other() {
        let mut doc = doc_with_image(ImagePlacement::WrapLeft);
        doc.paragraphs[0].runs.insert(
            1,
            Inline::Image(ImageRef {
                id: 10,
                asset_id: "photo".into(),
                width: 100.0,
                height: 90.0,
                placement: ImagePlacement::WrapLeft,
                ..Default::default()
            }),
        );
        let plan = layout(&doc);
        assert_eq!(plan.images.len(), 2);
        assert!(!plan.images[0].rect.intersects(plan.images[1].rect));
        assert_eq!(
            plan.paragraphs[0].map.model_len(),
            doc.paragraphs[0].char_len()
        );
    }

    #[test]
    fn deleting_content_reflows_back_and_removes_empty_continuation_pages() {
        let mut doc = Document::new();
        doc.paragraphs[0] = Paragraph::new(1, "Text to create several pages. ".repeat(500));
        assert!(layout(&doc).pages.len() > 2);
        doc.paragraphs[0] = Paragraph::new(1, "A short paragraph.");
        assert_eq!(layout(&doc).pages.len(), 1);
    }

    #[test]
    fn section_settings_preserve_landscape_paper() {
        let mut doc = Document::new();
        doc.page.width = 720.0;
        doc.page.height = 360.0;
        doc.paragraphs[0] = Paragraph::new(1, "First source page");
        let mut second = Paragraph::new(2, "Second source page");
        second.style.page_break_before = true;
        doc.paragraphs.push(second);
        let plan = layout(&doc);
        assert_eq!(plan.pages.len(), 2);
        assert_eq!(plan.pages[1].settings.width, 720.0);
        assert_eq!(plan.pages[1].settings.height, 360.0);
    }
}
