"""Recover editable lines and paragraphs from positioned PDFium text objects."""
from __future__ import annotations

from dataclasses import replace
from statistics import median

from .pdfium_edit import PageContent, TextRun


def _bounds(runs):
    return (min(r.bbox[0] for r in runs), min(r.bbox[1] for r in runs),
            max(r.bbox[2] for r in runs), max(r.bbox[3] for r in runs))


def _same_style(a: TextRun, b: TextRun) -> bool:
    return (a.font_name.split("+", 1)[-1] == b.font_name.split("+", 1)[-1]
            and a.color == b.color and a.opacity == b.opacity
            and a.render_mode == b.render_mode == 0 and abs(a.font_size - b.font_size) <= 0.05
            and abs(a.char_spacing - b.char_spacing) <= 0.05
            and abs(a.horizontal_scale - b.horizontal_scale) <= 0.1
            and abs(a.matrix_scale[0] / a.matrix_scale[1] -
                    b.matrix_scale[0] / b.matrix_scale[1]) <= 0.01)


def _horizontal(run: TextRun) -> bool:
    return (not run.skewed and abs(run.rotation) < 0.1 and min(run.matrix_scale) > 0
            and run.font_size > 0 and "\n" not in run.text and "\r" not in run.text)


def _join_line(parts, separators) -> TextRun:
    first = parts[0]
    if len(parts) == 1:
        return first
    text = _text(first)
    for sep, part in zip(separators, parts[1:]):
        text += sep + _text(part)
    return replace(first, index=min(r.index for r in parts), text=text.strip(" "), bbox=_bounds(parts),
                   native_ok=False, sources=tuple((r.index, r.text) for r in parts))


def _text(run):
    if run.mapped_text is None:
        return run.text
    # Preserve PDFium's inferred spaces within a show operation. Use mapped
    # whitespace at the edges, where extraction may insert synthetic spaces.
    leading = run.mapped_text[:len(run.mapped_text) - len(run.mapped_text.lstrip(" "))]
    trailing = run.mapped_text[len(run.mapped_text.rstrip(" ")):]
    return leading + run.text.strip(" ") + trailing if run.mapped_text.strip(" ") else run.mapped_text


def group_text(content: PageContent, markers=None) -> PageContent:
    def same_group(a, b):
        return markers is None or markers[a.index] == markers[b.index]

    visible = [r for r in content.runs if r.render_mode != 3 and r.opacity > 0]
    rows = []
    standalone = []
    # A row's first baseline is the reference, preventing gradual drift into adjacent rows.
    for run in sorted(visible, key=lambda r: (-r.baseline[1], r.baseline[0], r.index)):
        if not _horizontal(run) or run.render_mode != 0:
            if run.text.strip():
                standalone.append(run)
            continue
        if not rows or abs(rows[-1][0].baseline[1] - run.baseline[1]) > min(
                0.8, 0.12 * min(run.font_size, rows[-1][0].font_size)):
            rows.append([])
        rows[-1].append(run)

    rules = [obj.bbox for obj in content.objects if obj.kind == "path"]
    vertical = [r for r in rules if r[2] - r[0] <= 2 and r[3] - r[1] >= 4]
    horizontal = [r for r in rules if r[3] - r[1] <= 2 and r[2] - r[0] >= 4]
    lines = standalone
    for row in rows:
        parts, separators, blanks = [], [], []
        for run in sorted(row, key=lambda r: (r.baseline[0], r.index)):
            if not run.text.strip() and parts:
                blanks.append(run)
                continue
            if parts:
                prev = parts[-1]
                ink_left = run.bbox[0] if run.text.strip() else run.baseline[0]
                ink_right = prev.bbox[2] if prev.text.strip() else prev.baseline[0]
                gap = ink_left - ink_right
                em = min(prev.font_size, run.font_size)
                y = run.baseline[1]
                across_rule = any(y >= b - em * .2 and y <= t and
                                  prev.baseline[0] < (l + r) / 2 < run.baseline[0]
                                  for l, b, r, t in vertical)
                if (-0.35 * em <= gap <= .64 * em and not across_rule
                        and _same_style(prev, run) and same_group(prev, run)):
                    advance_gap = (run.baseline[0] - prev.advance_end - prev.char_spacing * prev.matrix_scale[0]
                                   if prev.advance_end is not None else gap - .07 * em)
                    space = (advance_gap > .15 * em and _text(prev) and _text(run)
                             and not _text(prev)[-1].isspace() and not _text(run)[0].isspace())
                    # PDFium may expose an explicitly positioned blank as a
                    # zero-ink object, with no character associated to it.
                    for blank in blanks:
                        if _same_style(prev, blank) and same_group(prev, blank):
                            parts.append(blank)
                            separators.append("")
                            if _text(blank).isspace():
                                space = False
                    separators.append(" " if space else "")
                    parts.append(run)
                    blanks = []
                    continue
                if any(p.text.strip() for p in parts):
                    lines.append(_join_line(parts, separators))
                parts, separators, blanks = [], [], []
            if run.text.strip():
                parts.append(run)
        if any(p.text.strip() for p in parts):
            lines.append(_join_line(parts, separators))

    # Match adjacent baselines in the same column. A short previous line, rule,
    # larger leading, or different style is evidence of a paragraph boundary.
    paragraphs: list[list[TextRun]] = []
    active: list[list[TextRun]] = []
    for line in sorted(lines, key=lambda r: (-r.baseline[1], r.baseline[0], r.index)):
        em = line.font_size
        x, y = line.baseline
        active = [p for p in active if p[-1].baseline[1] - y <= 1.65 * p[-1].font_size]
        candidates = []
        for paragraph in active:
            prev = paragraph[-1]
            px, py = prev.baseline
            leading = py - y
            if not (_horizontal(prev) and _horizontal(line) and _same_style(prev, line) and same_group(prev, line)
                    and .75 * em <= leading <= 1.65 * em and abs(px - x) <= .32 * em):
                continue
            if prev.bbox[2] - px < max(2.5 * em, .72 * (line.bbox[2] - x)):
                continue
            if len(paragraph) > 1 and abs(paragraph[-2].baseline[1] - py - leading) > .18 * em:
                continue
            if any(y + .25 * em < (b + t) / 2 < py and l < min(prev.bbox[2], line.bbox[2]) and r > x
                   for l, b, r, t in horizontal):
                continue
            candidates.append(paragraph)
        if len(candidates) == 1:
            candidates[0].append(line)
        else:
            paragraph = [line]
            paragraphs.append(paragraph)
            active.append(paragraph)

    blocks = []
    for paragraph in paragraphs:
        first = paragraph[0]
        if len(paragraph) == 1:
            blocks.append(first)
            continue
        sources = tuple((i, text) for line in paragraph for i, _, text in line.targets)
        blocks.append(replace(first, text="\n".join(line.text for line in paragraph),
                              bbox=_bounds(paragraph), native_ok=False, sources=sources,
                              lines=tuple(paragraph)))
    return replace(content, runs=tuple(sorted(lines, key=lambda r: r.index)),
                   blocks=tuple(sorted(blocks, key=lambda r: r.index)))
