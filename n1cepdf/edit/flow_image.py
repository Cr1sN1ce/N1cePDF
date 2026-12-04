"""Commit image stacking and text clearance as native PDF editing commands."""
from __future__ import annotations

import io
import math
from collections import deque

import pikepdf
from reportlab.pdfbase.pdfmetrics import stringWidth

from ..core.pdfium_lock import locked
from . import pdfium_edit as pe
from .commands import ContentSwap, RemoveObject
from .flow_annotations import AnnotationBand, AnnotationMove, annotation_bands, move_annotations
from .flow_text import FlowBuild, ReflowSwap, prepare_flow
from .fonts import metrics
from .objects import Comment, ImageBox, Ink, Markup, TextBox, bbox
from .session import EditPlan
from .writer import append_image


IMAGE_LAYOUTS = (
    ("inline", "In line with text (own line)"),
    ("square", "Square"),
    ("tight", "Tight"),
    ("through", "Through"),
    ("block", "Top and bottom"),
    ("above", "In front of text"),
    ("behind", "Behind text"),
)
_GAP = 8.0
_SIDE_WRAP = ("square", "tight", "through")


@locked
def plan_image_layout(session, page, key, image: ImageBox | pe.PageObjectInfo, mode: str) -> EditPlan:
    if mode not in dict(IMAGE_LAYOUTS):
        raise ValueError("Unknown image layout.")
    if session.doc.index_of_key(key) != page:
        raise pe.EditRefused("Select the image again. Its page has changed.")
    revision = session.doc.revision
    data = session.doc.snapshot_bytes()
    content = session._content_of(data, page)
    added = isinstance(image, ImageBox)
    if added:
        if session.layer.get(image.id) != image:
            raise pe.EditRefused("Select the image again. It has changed.")
        with pikepdf.open(io.BytesIO(data)) as pdf:
            append_image(pdf, page, image, session.catalog)
            output = io.BytesIO()
            pdf.save(output)
            data = output.getvalue()
        index = len(content.objects)
        content = session._content_of(data, page)
    else:
        index = image.index
    if not 0 <= index < len(content.objects) or content.objects[index].kind != "image":
        raise pe.EditRefused("Select the image again. It is no longer editable.")
    if not added and content.objects[index] != image:
        raise pe.EditRefused("Select the image again. It has changed.")

    title = dict(IMAGE_LAYOUTS)[mode]
    if mode in ("inline", "block", *_SIDE_WRAP):
        if session.doc.page_rotation(page):
            raise pe.EditRefused("Text clearance requires an upright page.")
        crop = session.doc.page_crop_box(page)
        pending = tuple(o for o in session.layer.on_page(key) if not added or o.id != image.id)
        if mode == "inline":
            obj = content.objects[index]
            neighbors = sorted(content.runs, key=lambda line: abs(line.baseline[1] - obj.bbox[3]))
            left = neighbors[0].baseline[0] if neighbors else crop[0] + 12
            width = obj.bbox[2] - obj.bbox[0]
            x = max(crop[0], min(left, crop[2] - width))
            if abs(x - obj.bbox[0]) > .1:
                data = pe.reflow_objects(data, page, content, (), (obj,), 0, dx=x - obj.bbox[0])
                content = session._content_of(data, page)
        if mode in _SIDE_WRAP:
            protected = frozenset(i - page for i, page_key in enumerate(session.doc.page_keys())
                                  if i > page and session.layer.on_page(page_key))
            result = _side_wrap(data, content, index, crop, pending, session.catalog, protected, mode)
        else:
            result = _clear_image_band(data, page, content, index, crop, pending)
        swap = ReflowSwap(session, key, result, title=title)
    else:
        output = pe.reorder_image(data, page, index, behind_text=mode == "behind")
        swap = ContentSwap(session, key, output, title)

    def commands():
        return [RemoveObject(session, image.id), swap] if added else [swap]

    return EditPlan(title, "native", key, revision, build=commands)


def _side_wrap(data, content, index, crop, pending, catalog, protected, mode) -> FlowBuild:
    left, bottom, right, top = content.objects[index].bbox
    blocks = [block for block in content.blocks
              if block.bbox[0] < right + _GAP and block.bbox[2] > left - _GAP
              and block.bbox[1] < top + _GAP and block.bbox[3] > bottom - _GAP]
    if not blocks:
        return FlowBuild(data, "", ())
    if len(blocks) != 1 or any(not isinstance(obj, (Comment, ImageBox, Ink, Markup)) for obj in pending):
        raise pe.EditRefused("Side wrapping needs one editable paragraph beside the image. Use Top and bottom here.")
    run = blocks[0]
    draft = prepare_flow(data, run, crop, 0, pending, protected_successors=protected, fixed_image=index)
    face, _, _, note = draft.layout(draft.text, catalog)
    style = draft.style
    asc, desc = (metric * style.size for metric in metrics(face))
    x, y = run.baseline
    alpha = None
    if mode != "square":
        if max(right - left, top - bottom) > 4096:
            raise pe.EditRefused("The displayed image is too large for contour wrapping. Use Square wrapping.")
        alpha = pe.image_alpha(data, run.page, index)
    words = deque(draft.text.split())
    placements = []
    row = 0

    def width(text):
        return (stringWidth(text, face.rl_name, style.size)
                + max(0, len(text) - 1) * style.char_spacing) * style.horizontal_scale / 100

    while words:
        baseline = y - row * draft.leading
        row += 1
        beside = baseline + asc > bottom - _GAP and baseline + desc < top + _GAP
        spans = [(x, draft.right)]
        if beside:
            occupied = _contour_intervals(alpha, (left, bottom, right, top), baseline + desc,
                                          baseline + asc, through=mode == "through")
            spans = _open_spans(x, draft.right, occupied)
            if mode != "through" and spans:
                spans = [max(spans, key=lambda pair: pair[1] - pair[0])]
        for start, end in spans:
            if not words:
                break
            available = end - start
            if beside and width(words[0]) > available:
                continue
            text = words.popleft()
            if width(text) > available:
                split = len(text) - 1
                while split > 0 and width(text[:split]) > available:
                    split -= 1
                if not split:
                    raise pe.EditRefused("There is no usable text width beside the image.")
                words.appendleft(text[split:])
                text = text[:split]
            while words and width(f"{text} {words[0]}") <= available:
                text += " " + words.popleft()
            placements.append((text, start, baseline))

    delta = min(0, (len(draft.lines) - row) * draft.leading)
    below = (*draft.downstream, *draft.annotations)
    near_image = [obj.bbox[3] for obj in below
                  if obj.bbox[0] < right + _GAP and obj.bbox[2] > left - _GAP
                  and obj.bbox[3] + delta > bottom - _GAP]
    if near_image:
        delta = min(delta, bottom - _GAP - max(near_image))
    return draft.build_placements(face, placements, delta, note)


def _contour_intervals(alpha, rect, line_bottom, line_top, *, through):
    left, bottom, right, top = rect
    if alpha is None:
        return [(left, right)]
    width, height = alpha.size
    y0 = max(0, math.floor((top - line_top - _GAP) * height / (top - bottom)))
    y1 = min(height, math.ceil((top - line_bottom + _GAP) * height / (top - bottom)))
    if y0 >= y1:
        return []
    band = alpha.crop((0, y0, width, y1))
    bounds = band.getbbox()
    if bounds is None:
        return []
    scale = (right - left) / width
    if not through:
        return [(left + bounds[0] * scale, left + bounds[2] * scale)]
    projection, _ = band.getprojection()
    intervals = []
    start = None
    for column, occupied in enumerate((*projection, 0)):
        if occupied and start is None:
            start = column
        elif not occupied and start is not None:
            intervals.append((left + start * scale, left + column * scale))
            start = None
    return intervals


def _open_spans(left, right, occupied):
    spans = []
    for start, end in occupied:
        if start - _GAP > left:
            spans.append((left, min(right, start - _GAP)))
        left = max(left, end + _GAP)
        if left >= right:
            break
    if left < right:
        spans.append((left, right))
    return spans


def _clear_image_band(data, page, content, index, crop, pending) -> FlowBuild:
    _, image_bottom, _, image_top = content.objects[index].bbox
    with pikepdf.open(io.BytesIO(data)) as pdf:
        bands = annotation_bands(pdf, pdf.pages[page])
    bands += tuple(AnnotationBand((), bbox(obj), (), True, obj) for obj in pending)
    objects = [obj for obj in content.objects if obj.index != index
               and not (obj.kind == "path" and obj.bbox[1] <= crop[1] + 2
                        and obj.bbox[3] >= crop[3] - 2 and obj.bbox[2] - obj.bbox[0] >= .9 * (crop[2] - crop[0]))]
    floor = image_bottom - _GAP
    # Include complete lines and objects intersecting the picture's vertical band.
    cutoff = image_top + _GAP
    extents = [obj.bbox for obj in (*objects, *bands)] + [line.bbox for line in content.runs]
    while above := [bounds[3] for bounds in extents if bounds[1] < cutoff < bounds[3]]:
        cutoff = max(above)
    lower = [obj for obj in (*objects, *bands) if obj.bbox[3] <= cutoff]
    if not lower:
        return FlowBuild(data, "", ())
    delta = min(0, floor - max(obj.bbox[3] for obj in lower))
    if not delta:
        return FlowBuild(data, "", ())
    if any(isinstance(obj, AnnotationBand) and isinstance(obj.pending, TextBox)
           and obj.pending.ocr_source is not None for obj in lower):
        raise pe.EditRefused("The image overlaps scanned text. Move it outside the scanned area.")

    groups: list[list] = [[]]
    moves = []
    offset = 0.0
    rows = []
    for obj in sorted(lower, key=lambda item: -item.bbox[3]):
        if rows and obj.bbox[3] > rows[-1][0] + .01:
            bottom, top, members = rows[-1]
            rows[-1] = min(bottom, obj.bbox[1]), top, [*members, obj]
        else:
            rows.append((obj.bbox[1], obj.bbox[3], [obj]))
    for bottom, top, members in rows:
        if bottom + delta + offset < crop[1] + 12:
            if top - bottom > crop[3] - crop[1] - 24:
                raise pe.EditRefused("A page element is too tall to move below the image.")
            groups.append([])
            offset = crop[3] - 12 - top - delta
        for obj in members:
            if isinstance(obj, AnnotationBand):
                moves.append(AnnotationMove(obj, len(groups) - 1, delta + offset))
            else:
                groups[-1].append((obj, delta + offset))

    base_ids = {obj.index for obj in content.objects}
    moved_ids = {obj.index for obj in lower if isinstance(obj, pe.PageObjectInfo)}
    results = []
    for i, group in enumerate(groups):
        kept = {obj.index for obj, _ in group}
        shift = group[0][1] if group else 0
        results.append(pe.reflow_objects(data, page, content, (), tuple(obj for obj, _ in group),
                                        shift, drop=(base_ids if i else moved_ids) - kept))

    with pikepdf.open(io.BytesIO(results[0])) as pdf:
        for i, donor_data in enumerate(results[1:], start=1):
            with pikepdf.open(io.BytesIO(donor_data)) as donor:
                continuation = donor.pages[page]
                for name in ("/Annots", "/StructParents", "/Tabs"):
                    if name in continuation.obj:
                        del continuation.obj[name]
                pdf.pages.insert(page + i, continuation)
        move_annotations(pdf, page, tuple(moves))
        output = io.BytesIO()
        pdf.save(output)
    count = len(groups) - 1
    return FlowBuild(output.getvalue(), "", tuple(moves), count, tuple(range(1, count + 1)))
