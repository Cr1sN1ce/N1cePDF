"""Grow and paginate a verified tagged table row with its native cell geometry."""
from __future__ import annotations

import io
from dataclasses import dataclass, replace

import pikepdf

from . import pdfium_edit as pe
from .flow_annotations import AnnotationMove, _parent_tree_entries
from .flow_text import FlowBuild
from .reflow_structure import object_markers
from .writer import append_replacement_text


@dataclass(frozen=True)
class Band:
    bottom: float
    top: float
    objects: tuple
    annotations: tuple = ()
    replacement: bool = False


def _row_bands(pdf, data, run, content):
    """Use the structure tree to locate rows; native rules supply their outer edges."""
    from .tagged_table import cell_owner, cell_rect

    owners = _parent_tree_entries(pdf).get(pdf.pages[run.page].obj.get("/StructParents"))
    markers = object_markers(data, run.page)
    cells = {}
    rows = {}
    selected = None
    ids = {i for i, _, _ in run.targets}
    for line in content.runs:
        marks = {markers[i][0] for i, _, _ in line.targets if len(markers[i]) == 1}
        if len(marks) != 1:
            continue
        mark = marks.pop()
        if mark not in cells:
            cells[mark] = cell_owner(pdf, owners, mark)
        cell = cells[mark]
        row = cell.get("/P") if cell is not None else None
        if row is None or row.get("/S") != "/TR":
            continue
        key = row.objgen
        rows.setdefault(key, []).append((cell, line))
        if ids.intersection(i for i, _, _ in line.targets):
            selected = key
    result = {}
    for key, members in rows.items():
        # Derive the per-row baseline envelope from non-spanning cells first.
        by_cell = {}
        for cell, line in members:
            by_cell.setdefault(cell.objgen, (cell, []))[1].append(line)
        singles = []
        spans = []
        for cell, lines in by_cell.values():
            attrs = cell.get("/A")
            attrs = list(attrs) if isinstance(attrs, pikepdf.Array) else [attrs]
            span = max((int(a.get("/RowSpan", 1)) for a in attrs if isinstance(a, pikepdf.Dictionary)), default=1)
            # A multiline cell is bounded using all its text, rather than an internal rule between lines.
            bounds = (min(p.bbox[0] for p in lines), min(p.bbox[1] for p in lines),
                      max(p.bbox[2] for p in lines), max(p.bbox[3] for p in lines))
            region = cell_rect(replace(lines[0], bbox=bounds), content.objects)
            (singles if span <= 1 else spans).append((region, span))
        regions = singles or spans
        parent = members[0][0].P.get("/P")
        if isinstance(parent, pikepdf.Dictionary) and parent.get("/S") in ("/THead", "/TBody", "/TFoot"):
            parent = parent.get("/P")
        table = parent.objgen if isinstance(parent, pikepdf.Dictionary) else key
        result[key] = (min(region[1] for region, _ in regions), max(region[3] for region, _ in regions), spans, table)
    return selected, result


def _merge_bands(bands):
    rows = []
    for band in sorted(bands, key=lambda item: (-item.top, item.bottom)):
        if rows and band.top > rows[-1].bottom + 2.05:
            prev = rows.pop()
            rows.append(Band(min(prev.bottom, band.bottom), max(prev.top, band.top),
                             prev.objects + band.objects, prev.annotations + band.annotations,
                             prev.replacement or band.replacement))
        else:
            rows.append(band)
    return rows


def grow_cell(data, content, run, marker, crop, bands, placements, face, style, ink_bottom):
    page = run.page
    with pikepdf.open(io.BytesIO(data)) as pdf:
        selected, rows = _row_bands(pdf, data, run, content)
    if selected is None:
        raise pe.EditRefused(f"Page {page + 1}: no unambiguous tagged row was found for the cell.")
    bottom, top, _, _ = rows[selected]
    growth = bottom - ink_bottom + 2
    if growth <= 0:
        raise pe.EditRefused(f"Page {page + 1}: the edited cell overlaps a neighboring text fragment.")
    left, low, right, high = crop
    height = high - low
    targets = {i for i, _, _ in run.targets}
    transforms = {}
    flow = []
    stationary = set()
    long_rules = []
    for obj in content.objects:
        if obj.index in targets:
            continue
        l, b, r, t = obj.bbox
        if obj.kind == "path" and r-l > .75*(right-left) and t-b > .75*height:
            stationary.add(obj.index)
            continue
        if obj.kind == "path" and t-b <= 2.5 and r-l >= 4 * (t-b):
            transform = (1, -growth if (b+t)/2 <= bottom + .5 else 0)
        elif obj.kind == "path" and t-b > 1.5 and b < top - .8 and t > bottom + .8:
            mapped_bottom = b - growth if b < top - .8 else b
            mapped_top = t - growth if t < top - .8 else t
            # Background fills and vertical borders keep their top edge attached
            # and keep their bottom edge attached to the row that follows.
            if b >= bottom - .8 and t < top - .8 and t > bottom + 1.5:
                mapped_top = t
            scale = (mapped_top - mapped_bottom) / (t - b)
            transform = (scale, mapped_bottom - b * scale)
        else:
            shift = -growth if b < bottom - .38 or (obj.kind == "path" and t <= bottom + .8) else 0
            transform = (1, shift)
        transforms[obj.index] = transform
        scale, shift = transform
        if (obj.kind == "path" and r - l <= 2 and
                sum(b < row_top - 1 and t > row_bottom + 1 for row_bottom, row_top, _, _ in rows.values()) > 1):
            long_rules.append((obj, b * scale + shift, t * scale + shift))
        else:
            flow.append(Band(b * scale + shift, t * scale + shift, (obj.index,)))

    for band in bands:
        l, b, r, t = band.bbox
        dy = -growth if t <= bottom + .8 else 0
        flow.append(Band(b + dy, t + dy, (), ((band, dy),)))
    flow.append(Band(bottom - growth, top, (), replacement=True))
    row_order = sorted(rows, key=lambda key: -rows[key][1])
    for index, key in enumerate(row_order):
        b, t, spans, table = rows[key]
        if key != selected:
            dy = -growth if t <= bottom + 1 else 0
            flow.append(Band(b + dy, t + dy, ()))
        for _, span in spans:
            connected = [k for k in row_order[index:] if rows[k][3] == table][:span]
            if len(connected) != span:
                raise pe.EditRefused(f"Page {page + 1}: a row span crosses an existing page boundary.")
            block_bottom = min(rows[k][0] - (growth if rows[k][1] <= bottom + 1 or k == selected else 0)
                               for k in connected)
            flow.append(Band(block_bottom, t - (growth if t <= bottom + 1 else 0), ()))

    groups = [[]]
    extents = [[]]
    repeat_rules = [[]]
    replacement_rows = [[]]
    replacement_start = None
    offset = 0.0
    moves = []
    usable = height - 24
    by_index = {o.index: o for o in content.objects}
    split_bottom = None
    for band in _merge_bands(flow):
        lines = placements if band.replacement else ()
        if (split_bottom is not None and not lines and not band.annotations and band.objects
                and abs(band.top - split_bottom) <= 2.5
                and all(by_index[i].kind == "path" and by_index[i].bbox[3] - by_index[i].bbox[1] <= 2.5
                        for i in band.objects)):
            dy = max(0, low + 12 - offset - band.bottom)
            for index in band.objects:
                scale, shift = transforms[index]
                groups[-1].append((index, (scale, shift + offset + dy)))
            continue
        slices = _split_band(band, lines, by_index, transforms, face, style, usable, page)
        split_bottom = band.bottom if len(slices) > 1 else None
        for part_number, (part, text, decorations) in enumerate(slices):
            if part_number or part.bottom + offset < low + 12 - .01:
                groups.append([])
                extents.append([])
                repeat_rules.append([])
                replacement_rows.append([])
                offset = high - 12 - part.top
            extents[-1].append((part.bottom, part.top, offset))
            for index in part.objects:
                scale, shift = transforms[index]
                groups[-1].append((index, (scale, shift + offset)))
            for index, (l, b, r, t) in decorations:
                repeat_rules[-1].append((index, (l, b + offset, r, t + offset)))
            for annotation, dy in part.annotations:
                if dy + offset or len(groups) > 1:
                    moves.append(AnnotationMove(annotation, len(groups) - 1, dy + offset))
            if text:
                if replacement_start is None:
                    replacement_start = len(groups) - 1, offset
                replacement_rows[-1].extend((value, x, y + offset) for value, x, y in text)
    if replacement_start is None:
        raise pe.EditRefused("The edited row could not be placed.")

    for rule, b, t in long_rules:
        segments = []
        for position, ext in enumerate(extents):
            if not ext:
                continue
            lower = max(b, min(e[0] for e in ext))
            upper = min(t, max(e[1] for e in ext))
            if upper - lower > .01:
                segments.append((position, lower, upper, ext[0][2]))
        if not segments:
            raise pe.EditRefused(f"Page {page + 1}: a table border could not be placed.")
        position, lower, upper, pos_offset = segments[0]
        scale = (upper - lower) / (rule.bbox[3] - rule.bbox[1])
        groups[position].append((rule.index, (scale, lower + pos_offset - scale * rule.bbox[1])))
        for position, lower, upper, pos_offset in segments[1:]:
            repeat_rules[position].append((rule.index, (rule.bbox[0], lower + pos_offset,
                                                        rule.bbox[2], upper + pos_offset)))

    all_ids = {o.index for o in content.objects}
    results = []
    for index, group in enumerate(groups):
        vertical = dict(group)
        keep = set(vertical) | (stationary if index == 0 else set())
        result = pe.reflow_objects(data, page, content, run.targets, (), 0,
                                   drop=all_ids - keep - targets, vertical=vertical)
        geometry = list(repeat_rules[index])
        if index and index == replacement_start[0]:
            for obj in content.objects:
                l, b, r, t = obj.bbox
                if (obj.kind == "path" and obj.index not in keep and .01 < t-b <= 2.5 and r-l >= 16
                        and abs((b+t)/2 - top) <= .5):
                    geometry.append((obj.index, (l, b+replacement_start[1], r, t+replacement_start[1])))
        if geometry:
            result = _repeat_rules(data, result, page, geometry)
        if rows_to_draw := replacement_rows[index]:
            result = append_replacement_text(result, page, rows_to_draw, face, style, run.opacity, mcid=marker)
            pe.verify_replacement_text(result, page, rows_to_draw)
        results.append(result)
    with pikepdf.open(io.BytesIO(results[0])) as pdf:
        for index, result in enumerate(results[1:], start=1):
            with pikepdf.open(io.BytesIO(result)) as donor:
                continuation = donor.pages[page]
                for name in ("/Annots", "/StructParents", "/Tabs"):
                    if name in continuation.obj:
                        del continuation.obj[name]
                pdf.pages.insert(page + index, continuation)
        output = io.BytesIO()
        pdf.save(output)
    count = len(results) - 1
    return FlowBuild(output.getvalue(), "", tuple(moves), count, tuple(range(1, count + 1)),
                     replacement_mark=(marker, len(targets)))


def _split_band(band, lines, objects, transforms, face, style, usable, page):
    if band.top - band.bottom <= usable:
        return [(band, lines, ())]
    from .fonts import metrics

    if not band.replacement:
        raise pe.EditRefused(f"Page {page + 1}: unrelated content is too tall to paginate.")
    ascent, descent = metrics(face)
    line_bounds = [(line, line[2] + descent * style.size, line[2] + ascent * style.size)
                   for line in lines]
    atomic, splittable = [], []
    for index in band.objects:
        obj = objects[index]
        l, b, r, t = obj.bbox
        scale, dy = transforms[index]
        bounds = b * scale + dy, t * scale + dy
        if obj.kind == "path" and t - b > 2.5:
            splittable.append((index, l, r, *bounds))
        else:
            atomic.append((index, *bounds))
    annotations = [(item, dy, item.bbox[1] + dy, item.bbox[3] + dy) for item, dy in band.annotations]
    obstacles = [(b, t) for _, b, t in (*atomic, *line_bounds)]
    obstacles.extend((b, t) for _, _, b, t in annotations)
    content_floor = min((b for _, b, _ in line_bounds), default=band.top)
    content_floor = min(content_floor, *(b for i, b, _ in atomic if objects[i].kind != "path"), band.top)
    content_floor = min(content_floor, *(b for _, _, b, _ in annotations), band.top)
    boundaries = [band.top]
    while boundaries[-1] - band.bottom > usable:
        current = boundaries[-1]
        cut = current - usable
        while True:
            above = [top + .15 for bottom, top in obstacles if bottom - .1 < cut < top + .1]
            if not above:
                break
            cut = max(above)
            if cut >= current - .5:
                raise pe.EditRefused(f"Page {page + 1}: there is no break between a table object and its annotation.")
        if content_floor >= cut and not any(bottom < cut < top for bottom, top in obstacles):
            # A trailing slice containing only bottom padding and borders
            # belongs at the bottom of this page, not on an empty new page.
            trimmed = []
            for index, b, t in atomic:
                if t <= cut and objects[index].kind == "path":
                    shift = cut - b
                    scale, dy = transforms[index]
                    transforms[index] = (scale, dy + shift)
                    b, t = b + shift, t + shift
                trimmed.append((index, b, t))
            atomic = trimmed
            boundaries.append(cut)
            break
        boundaries.append(cut)
    else:
        boundaries.append(band.bottom)
    result = []
    first_piece = set()
    for top, bottom in zip(boundaries, boundaries[1:]):
        def inside(b, t):
            center = (b + t) / 2
            return bottom <= center < top or center == band.top == top
        native = [index for index, b, t in atomic if inside(b, t)]
        ann = tuple((item, dy) for item, dy, b, t in annotations if inside(b, t))
        text = tuple(line for line, b, t in line_bounds if inside(b, t))
        copies = []
        for index, l, r, b, t in splittable:
            lower, upper = max(b, bottom), min(t, top)
            if upper - lower <= .01:
                continue
            if index not in first_piece and lower == b and upper == t:
                native.append(index)
                first_piece.add(index)
            elif index not in first_piece:
                source = objects[index].bbox
                scale = (upper - lower) / (source[3] - source[1])
                transforms[index] = (scale, lower - source[1] * scale)
                native.append(index)
                first_piece.add(index)
            else:
                copies.append((index, (l, lower, r, upper)))
        result.append((Band(bottom, top, tuple(native), ann), text, copies))
    return result


def _repeat_rules(data, result, page, geometry):
    """Redraw shared rectangular rules as artifacts on the continuation."""
    import ctypes
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    from ..core.pdfium_lock import PDFIUM_LOCK

    ops = []
    with PDFIUM_LOCK, pdfium.PdfDocument(data) as native, pe._open_page(native, page) as (_, _, objects):
        for index, (l, b, r, t) in geometry:
            path = objects[index].raw
            fill, stroke = ctypes.c_int(), ctypes.c_int()
            if not raw.FPDFPath_GetDrawMode(path, fill, stroke):
                raise pe.EditRefused("Could not read the table border style.")
            rgba = [ctypes.c_uint() for _ in range(4)]
            segments = raw.FPDFPath_CountSegments(path)
            if fill.value and not stroke.value and segments in (4, 5):
                if raw.FPDFPageObj_GetFillColor(path, *rgba) and rgba[3].value == 255:
                    rgb = " ".join(f"{channel.value / 255:.5f}" for channel in rgba[:3])
                    ops.append(f"{rgb} rg {l:.5f} {b:.5f} {r-l:.5f} {t-b:.5f} re f")
                    continue
            if stroke.value and not fill.value and segments == 2:
                width = ctypes.c_float()
                if (raw.FPDFPageObj_GetStrokeColor(path, *rgba) and rgba[3].value == 255
                        and raw.FPDFPageObj_GetStrokeWidth(path, width)):
                    rgb = " ".join(f"{channel.value / 255:.5f}" for channel in rgba[:3])
                    if r-l > t-b:
                        y = (b+t)/2
                        ops.append(f"{rgb} RG {width.value:.5f} w {l:.5f} {y:.5f} m {r:.5f} {y:.5f} l S")
                    else:
                        x = (l+r)/2
                        ops.append(f"{rgb} RG {width.value:.5f} w {x:.5f} {b:.5f} m {x:.5f} {t:.5f} l S")
                    continue
            # A candidate shared horizontal edge can be an unrelated decoration.
            if t - b > 2:
                raise pe.EditRefused("A spanning border has a custom appearance that cannot be repeated.")
    if not ops:
        return result
    with pikepdf.open(io.BytesIO(result)) as pdf:
        pdf.pages[page].contents_add(("\nq /Artifact BMC\n" + "\n".join(ops) + "\nEMC Q\n").encode(), prepend=True)
        out = io.BytesIO()
        pdf.save(out)
        return out.getvalue()
