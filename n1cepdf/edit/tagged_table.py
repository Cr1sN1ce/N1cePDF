"""Local edits to verified text in tagged table cells."""
from __future__ import annotations

import io
from dataclasses import replace
from statistics import median

import pikepdf
from reportlab.pdfbase.pdfmetrics import stringWidth

from . import pdfium_edit as pe
from .flow_annotations import _parent_tree_entries, annotation_bands
from .flow_text import FlowBuild
from .reflow_structure import object_markers
from .fonts import metrics
from .session import default_style
from .writer import append_replacement_text, wrap_text


def cell_owner(pdf, owners, marker):
    if not isinstance(owners, pikepdf.Array) or not 0 <= marker < len(owners):
        return None
    node = owners[marker]
    visited = set()
    roles = pdf.Root.StructTreeRoot.get("/RoleMap", {})
    while isinstance(node, pikepdf.Dictionary) and node.objgen not in visited:
        role = str(node.get("/S"))
        if str(roles.get(role, role)) in ("/TD", "/TH"):
            return node
        visited.add(node.objgen)
        node = node.get("/P")
    return None


def cell_rect(run, objects, sibling_left=None):
    """Read local edges; a rule elsewhere in the table cannot bound a merged cell."""
    l, b, r, t = run.bbox
    vertical, horizontal = [], []
    for obj in objects:
        if obj.kind != "path":
            continue
        x1, y1, x2, y2 = obj.bbox
        if x2 - x1 <= 2 and y1 <= b + 1 and y2 >= t - 1:
            vertical.append((x1 + x2) / 2)
        if y2 - y1 <= 2 and x1 <= l + 1 and x2 >= r - 1:
            horizontal.append((y1 + y2) / 2)
    return (max((x for x in vertical if x < l), default=l - 1),
            max((y for y in horizontal if y < b), default=min(b - 1, run.baseline[1] - .30 * run.font_size)),
            min((x for x in vertical if x > r and (sibling_left is None or x <= sibling_left)),
                default=max(r + 1, sibling_left - 2) if sibling_left is not None else r + 1),
            min((y for y in horizontal if y > t), default=max(t + 1, run.baseline[1] + 1.03 * run.font_size)))


def run_style(run):
    if abs(run.rotation) > .1 or run.skewed or run.render_mode != 0 or min(run.matrix_scale) <= 0:
        raise pe.EditRefused(f"Page {run.page + 1}: this text uses transformed or clipped glyphs.")
    return replace(default_style(run), size=run.font_size, color=run.color,
                   char_spacing=run.char_spacing * run.matrix_scale[1],
                   horizontal_scale=run.horizontal_scale * run.matrix_scale[0] / run.matrix_scale[1])


def intersects(a, b, pad=.15):
    return a[0] < b[2] - pad and b[0] < a[2] - pad and a[1] < b[3] - pad and b[1] < a[3] - pad


def sibling_left_edge(pdf, data, content, run, marker):
    entry = _parent_tree_entries(pdf).get(pdf.pages[run.page].obj.get("/StructParents"))
    owner = cell_owner(pdf, entry, marker)
    row = owner.get("/P") if owner is not None else None
    if row is None or row.get("/S") != "/TR":
        return None
    markers = object_markers(data, run.page)
    left_edges = []
    cells = {}
    for candidate in content.runs:
        if candidate.bbox[0] <= run.bbox[2] + 2:
            continue
        ids = markers[candidate.index]
        if len(ids) != 1:
            continue
        if ids[0] not in cells:
            cells[ids[0]] = cell_owner(pdf, entry, ids[0])
        peer = cells[ids[0]]
        parent = peer.get("/P") if peer is not None else None
        if parent is not None and parent.objgen == row.objgen and peer.objgen != owner.objgen:
            left_edges.append(candidate.bbox[0])
    return min(left_edges, default=None)


def rewrite_cell(data, content, run, marker, value, catalog, crop=None):
    style = run_style(run)
    with pikepdf.open(io.BytesIO(data)) as pdf:
        sibling_left = sibling_left_edge(pdf, data, content, run, marker)
        bands = annotation_bands(pdf, pdf.pages[run.page])
    _, bottom, right, top = cell_rect(run, content.objects, sibling_left)
    x, y = run.baseline
    face, missing, _ = catalog.resolve(style.family, style.bold, style.italic, value)
    if face is None or missing:
        raise pe.EditRefused(f"Page {run.page + 1}: no available font covers this cell.")
    source_lines = run.lines or (run,)
    gaps = [a.baseline[1] - b.baseline[1] for a, b in zip(source_lines, source_lines[1:])]
    leading = median(gaps) if gaps else style.size * 1.18
    width = right - x - .5
    lines = wrap_text(value, face.rl_name, style.size, width, style.char_spacing, style.horizontal_scale)
    ascent, descent = metrics(face)
    targets = {i for i, _, _ in run.targets}
    peers = [o for o in content.objects if o.index not in targets and o.kind in ("text", "image", "form")]
    placements = []
    ink_bottom = y
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        baseline = y - leading * index
        ink_width = (stringWidth(line, face.rl_name, style.size) + max(0, len(line)-1) * style.char_spacing) * style.horizontal_scale / 100
        rect = (x, baseline + descent * style.size, x + ink_width, baseline + ascent * style.size)
        if rect[2] > right or rect[3] > top + 1 or any(
                intersects(rect, peer.bbox) and peer.bbox[3] > bottom + .5 for peer in peers):
            raise pe.EditRefused(f"Page {run.page + 1}: the edited text does not fit in its table cell.")
        placements.append((line, x, baseline))
        ink_bottom = min(rect[1], ink_bottom)
    # Keep a linked cell's text inside its existing annotation targets.
    for band in bands:
        if not intersects(run.bbox, band.bbox):
            continue
        if not placements or len(placements) != len(source_lines):
            raise pe.EditRefused(f"Page {run.page + 1}: the edit would change the linked cell's annotation area.")
        if any(x + stringWidth(line, face.rl_name, style.size) * style.horizontal_scale / 100 > band.bbox[2] + .25
               for line, x, _ in placements):
            raise pe.EditRefused(f"Page {run.page + 1}: the edited text exceeds the linked cell's annotation area.")
    if ink_bottom < bottom - .5 and crop is not None:
        from .tagged_table_flow import grow_cell
        return grow_cell(data, content, run, marker, crop, bands, placements, face, style, ink_bottom)
    output = pe.remove_text_sources(data, run.page, content, run.targets)
    if placements:
        output = append_replacement_text(output, run.page, placements, face, style, run.opacity, mcid=marker)
        pe.verify_replacement_text(output, run.page, placements)
    return FlowBuild(output, "", (), replacement_mark=(marker, len(targets)))
