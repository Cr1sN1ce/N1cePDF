"""Logical text for explicit reconstruction, with references to the original page objects."""
from __future__ import annotations

from dataclasses import dataclass, replace

from .pdfium_edit import EditRefused, TextRun


@dataclass(frozen=True)
class StyleSpan:
    text: str
    source: TextRun
    href: str = ""


@dataclass(frozen=True)
class Paragraph:
    page: int
    spans: tuple[StyleSpan, ...]


@dataclass(frozen=True)
class Grid:
    columns: tuple[float, ...]
    rows: tuple[float, ...]
    merges: tuple[tuple[int, int, int, int], ...] = ()
    bordered: bool = True


@dataclass(frozen=True)
class Table:
    cells: tuple[tuple[tuple[StyleSpan, ...], ...], ...]
    merges: tuple[tuple[int, int, int, int], ...] = ()
    bordered: bool = True
    page: int = 0


def ruled_grid(objects) -> Grid | None:
    horizontal, vertical = [], []
    for obj in objects:
        if obj.kind == "text":
            continue
        l, b, r, t = obj.bbox
        if obj.kind != "path":
            return None
        if t - b <= 2 and r - l >= 8:
            horizontal.append(((b + t) / 2, l, r))
        elif r - l <= 2 and t - b >= 8:
            vertical.append(((l + r) / 2, b, t))
        else:
            return None
    horizontal, vertical = _joined_rules(horizontal), _joined_rules(vertical)
    ys = tuple(sorted({line[0] for line in horizontal}, reverse=True))
    xs = tuple(sorted({line[0] for line in vertical}))
    if not (3 <= len(ys) <= 101 and 3 <= len(xs) <= 33):
        return None
    if any(a - b < 4 for a, b in zip(ys, ys[1:])) or any(b - a < 4 for a, b in zip(xs, xs[1:])):
        return None
    def covers(rules, at, start, end):
        return any(abs(at - p) < .3 and a <= start + 2 and b >= end - 2 for p, a, b in rules)

    if not all(covers(horizontal, y, xs[0], xs[-1]) for y in (ys[0], ys[-1])):
        return None
    if not all(covers(vertical, x, ys[-1], ys[0]) for x in (xs[0], xs[-1])):
        return None
    if any(not any(abs(a - bound) <= 2 for bound in xs) or not any(abs(b - bound) <= 2 for bound in xs)
           for _, a, b in horizontal):
        return None
    if any(not any(abs(a - bound) <= 2 for bound in ys) or not any(abs(b - bound) <= 2 for bound in ys)
           for _, a, b in vertical):
        return None
    return _merged_grid(xs, ys, horizontal, vertical, covers)


def _merged_grid(xs, ys, horizontal, vertical, covers):
    remaining = {(row, col) for row in range(len(ys) - 1) for col in range(len(xs) - 1)}
    merges = []
    while remaining:
        first = min(remaining)
        remaining.remove(first)
        group, stack = {first}, [first]
        while stack:
            row, col = stack.pop()
            for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                neighbor = (row + dr, col + dc)
                if neighbor not in remaining:
                    continue
                if dr:
                    wall = covers(horizontal, ys[max(row, neighbor[0])], xs[col], xs[col + 1])
                else:
                    wall = covers(vertical, xs[max(col, neighbor[1])], ys[row + 1], ys[row])
                if not wall:
                    remaining.remove(neighbor)
                    group.add(neighbor)
                    stack.append(neighbor)
        r0, c0 = min(row for row, _ in group), min(col for _, col in group)
        nr = max(row for row, _ in group) - r0 + 1
        nc = max(col for _, col in group) - c0 + 1
        if nr * nc != len(group):
            return None
        if len(group) > 1:
            if any(covers(horizontal, ys[r], xs[c], xs[c + 1])
                   for r in range(r0 + 1, r0 + nr) for c in range(c0, c0 + nc)):
                return None
            if any(covers(vertical, xs[c], ys[r + 1], ys[r])
                   for r in range(r0, r0 + nr) for c in range(c0 + 1, c0 + nc)):
                return None
            merges.append((r0, c0, nr, nc))
    return Grid(xs, ys, tuple(merges))


def _joined_rules(rules):
    aligned = []
    for coordinate, start, end in sorted(rules):
        if not aligned or abs(aligned[-1][0] - coordinate) > .25:
            aligned.append((coordinate, []))
        aligned[-1][1].append((start, end))
    joined = []
    for coordinate, segments in aligned:
        for start, end in sorted(segments):
            if joined and joined[-1][0] == coordinate and start <= joined[-1][2] + 2:
                _, first, last = joined[-1]
                joined[-1] = (coordinate, first, max(last, end))
            else:
                joined.append((coordinate, start, end))
    return joined


def _table_parts(blocks, grid):
    before, after = [], []
    cells = [[[] for _ in grid.columns[1:]] for _ in grid.rows[1:]]
    source = [line for b in blocks for line in (
        (b.lines or (b,)) if b.bbox[1] < grid.rows[0] and b.bbox[3] > grid.rows[-1] else (b,))]
    for block in source:
        if abs(block.rotation) > .1 or block.skewed:
            raise EditRefused("The table contains transformed text.")
        l, b, r, t = block.bbox
        if b >= grid.rows[0]:
            before.append(block)
        elif t <= grid.rows[-1]:
            after.append(block)
        else:
            row = next((i for i, (top, bottom) in enumerate(zip(grid.rows, grid.rows[1:]))
                        if top >= t and bottom <= b), None)
            col = next((i for i, (left, right) in enumerate(zip(grid.columns, grid.columns[1:]))
                        if left <= l and right >= r), None)
            merged = next(((rr, cc) for rr, cc, nr, nc in grid.merges
                           if grid.rows[rr] >= t and grid.rows[rr + nr] <= b
                           and grid.columns[cc] <= l and grid.columns[cc + nc] >= r), None)
            if merged is not None:
                row, col = merged
            if row is None or col is None:
                raise EditRefused("Text crosses a table boundary.")
            cells[row][col].append(block)
    table = Table(tuple(tuple(tuple(
        StyleSpan(("\u2028" if i else "") + run.text.strip(), run)
        for i, run in enumerate(_reading_order(cell))) for cell in row) for row in cells),
        grid.merges, grid.bordered)
    return before, table, after


def reconstructed_paragraphs(pages) -> tuple[Paragraph | Table, ...]:
    paragraphs = []
    for page, (blocks, unmapped, complex_page) in enumerate(pages):
        if unmapped or complex_page is True:
            raise EditRefused("The PDF contains graphics, annotations or unmapped text.")
        if complex_page is False:
            complex_page = _borderless_grid(blocks) or False
        if isinstance(complex_page, Grid):
            before, table, after = _table_parts(blocks, complex_page)
            paragraphs.extend(replace(paragraph, page=page)
                              for paragraph in reconstructed_paragraphs([(before, (), False)]))
            paragraphs.append(replace(table, page=page))
            paragraphs.extend(replace(paragraph, page=page)
                              for paragraph in reconstructed_paragraphs([(after, (), False)]))
            continue
        ordered = _reading_order(blocks)
        current = []
        previous = None
        for block in ordered:
            if abs(block.rotation) > .1 or block.skewed:
                raise EditRefused("This layout contains transformed text.")
            text = " ".join(line.text.strip() for line in (block.lines or (block,)))
            if not text:
                continue
            if previous is not None and abs(previous.baseline[1] - block.baseline[1]) < 1:
                gap = block.bbox[0] - previous.bbox[2]
                size = min(previous.font_size, block.font_size)
                if previous.lines or block.lines or not -.3 * size <= gap <= .85 * size:
                    raise EditRefused("The page has separate text areas on the same line.")
                separator = " " if gap > .15 * size or (previous.mapped_text or previous.text).endswith(" ") else ""
                current.append(StyleSpan(separator + text, block))
            else:
                if current:
                    paragraphs.append(Paragraph(page, tuple(current)))
                current = [StyleSpan(text, block)]
            previous = block
        if current:
            paragraphs.append(Paragraph(page, tuple(current)))
    return tuple(paragraphs)


def _borderless_grid(blocks):
    rows = []
    lines = [line for block in blocks for line in (block.lines or (block,))]
    for block in sorted(lines, key=lambda b: (-b.baseline[1], b.bbox[0])):
        if not rows or abs(rows[-1][0].baseline[1] - block.baseline[1]) > 2:
            rows.append([])
        rows[-1].append(block)
    groups = []
    for row in rows:
        row.sort(key=lambda b: b.bbox[0])
        suitable = (2 <= len(row) <= 16 and all(not b.lines and abs(b.rotation) < .1 for b in row)
                    and all(b.bbox[0] - a.bbox[2] > max(a.font_size, b.font_size) for a, b in zip(row, row[1:])))
        if not suitable:
            groups.append([])
            continue
        if (not groups or not groups[-1] or len(groups[-1][-1]) != len(row)
                or any(abs(a.bbox[0] - b.bbox[0]) > 4 and abs(a.bbox[2] - b.bbox[2]) > 4
                       for a, b in zip(groups[-1][-1], row))
                or groups[-1][-1][0].baseline[1] - row[0].baseline[1] > 4 * row[0].font_size):
            groups.append([])
        groups[-1].append(row)
    candidates = [g for g in groups if len(g) >= 3
                  and (len(g[0]) >= 3 or any(any(ch.isdigit() for ch in b.text) for row in g[1:] for b in row[1:]))]
    if len(candidates) != 1:
        return None
    rows = candidates[0]
    columns = list(zip(*rows))
    lefts = [min(b.bbox[0] for b in col) for col in columns]
    rights = [max(b.bbox[2] for b in col) for col in columns]
    tops = [max(b.bbox[3] for b in row) for row in rows]
    bottoms = [min(b.bbox[1] for b in row) for row in rows]
    if any(a >= b for a, b in zip(rights, lefts[1:])) or any(a <= b for a, b in zip(bottoms, tops[1:])):
        return None
    return Grid((lefts[0] - .01, *((a + b) / 2 for a, b in zip(rights, lefts[1:])), rights[-1] + .01),
                (tops[0] + .01, *((a + b) / 2 for a, b in zip(bottoms, tops[1:])), bottoms[-1] - .01),
                bordered=False)


def _reading_order(blocks):
    by_row = sorted(blocks, key=lambda block: (-block.baseline[1], block.baseline[0]))
    by_column = sorted(blocks, key=lambda block: block.bbox[0])
    candidates = []
    for split in range(2, len(by_column) - 1):
        left, right = by_column[:split], by_column[split:]
        gap = min(block.bbox[0] for block in right) - max(block.bbox[2] for block in left)
        if gap < max(block.font_size for block in blocks) * 2:
            continue
        # Require overlapping vertical ranges so ordinary indented text does not
        # get moved ahead of the paragraph that precedes it.
        if min(max(b.bbox[3] for b in left), max(b.bbox[3] for b in right)) <= max(
                min(b.bbox[1] for b in left), min(b.bbox[1] for b in right)):
            continue
        candidates.append((gap, left, right))
    if not candidates:
        return by_row
    _, left, right = max(candidates, key=lambda split: split[0])
    return [*sorted(left, key=lambda block: -block.baseline[1]),
            *sorted(right, key=lambda block: -block.baseline[1])]
