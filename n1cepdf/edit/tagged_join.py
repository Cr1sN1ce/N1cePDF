"""Join adjacent native paragraphs while keeping each source MCID and style."""
from __future__ import annotations

import io
import re

import pikepdf
from reportlab.pdfbase.pdfmetrics import stringWidth

from . import pdfium_edit as pe
from .flow_annotations import AnnotationMove, annotation_bands, touches_flow
from .flow_text import FlowBuild
from .fonts import metrics
from .writer import append_replacement_text


def join_tagged_paragraphs(drafts, values, catalog):
    first, last = drafts[0], drafts[-1]
    if any(d.run.page != first.run.page for d in drafts):
        raise pe.EditRefused("This join crosses an original page boundary. Keep the page break to preserve both source layouts.")
    page = first.run.page
    left, baseline = first.run.baseline
    leading = max(d.leading for d in drafts)
    targets = tuple(target for draft in drafts for target in draft.run.targets)
    ids = {target[0] for target in targets}
    if len(ids) != len(targets) or any(abs(d.run.baseline[0] - left) > 16 for d in drafts):
        raise pe.EditRefused(f"Page {page + 1}: the selected paragraphs do not share one text column.")
    area = (min(d.run.bbox[0] for d in drafts), last.run.bbox[1],
            max(d.run.bbox[2] for d in drafts), first.run.bbox[3])
    with pikepdf.open(io.BytesIO(first.data)) as pdf:
        bands = annotation_bands(pdf, pdf.pages[page])
    if any(touches_flow(band, (area,)) for band in bands):
        raise pe.EditRefused(f"Page {page + 1}: the join intersects an annotation. Its original text anchors are preserved.")
    if any(o.index not in ids and o.bbox[0] < area[2] and o.bbox[2] > area[0] and o.bbox[1] < area[3] for o in first.downstream
           if o.bbox[3] > area[1] + .25):
        raise pe.EditRefused(f"Page {page + 1}: another object occupies the join area.")
    faces, rows, y, bottom = layout_join(drafts, values, catalog, left, baseline,
                                        min(draft.right for draft in drafts), leading)
    downstream = tuple(o for o in last.downstream if o.index not in ids)
    delta = y - last.lines[-1].baseline[1]
    if downstream:
        delta = min(delta, bottom - max(o.bbox[3] for o in downstream) - .25)
    if bottom < first.crop[1] or any(o.bbox[1] + delta < first.crop[1] for o in (*downstream, *last.annotations)):
        raise pe.EditRefused(f"Page {page + 1}: this merge would overflow the page. Shorten the selection before merging.")
    data = pe.reflow_objects(first.data, page, first.content, targets, downstream, delta)
    for draft, face, placements in zip(drafts, faces, rows, strict=True):
        if placements:
            data = append_replacement_text(data, page, placements, face, draft.style, draft.run.opacity,
                                           mcid=draft.replacement_mark[0])
    pe.verify_replacement_text(data, page, [placement for row in rows for placement in row])
    moves = tuple(AnnotationMove(band, 0, delta) for band in last.annotations) if delta else ()
    return FlowBuild(data, "", moves, replacement_mark=tuple(draft.replacement_mark for draft in drafts))


def layout_join(drafts, values, catalog, left, baseline, right, leading):
    page = drafts[0].run.page
    rows = [[] for _ in drafts]
    faces = []
    x, y = left, baseline
    bottom = baseline
    for index, (draft, value) in enumerate(zip(drafts, values, strict=True)):
        style = draft.style
        face, missing, _ = catalog.resolve(style.family, style.bold, style.italic, value)
        if face is None or missing:
            raise pe.EditRefused("No available font covers this text.")
        faces.append(face)

        def measure(text):
            return (stringWidth(text, face.rl_name, style.size) + len(text) * style.char_spacing) * style.horizontal_scale / 100

        space = measure(" ") if x > left and index else 0
        for token in re.findall(r"\n|[^\S\n]+|[^\s]+", value):
            if token == "\n":
                x, y, space = left, y - leading, 0
                continue
            if token.isspace():
                space = measure(token) if x > left else 0
                continue
            width = measure(token)
            if width > right - left:
                raise pe.EditRefused(f"Page {page + 1}: a word in the merged paragraph exceeds the column width.")
            if x + space + width > right:
                x, y, space = left, y - leading, 0
            # Keep whitespace in the text operators when it fits on the line.
            if space and x > left:
                token = " " + token
            if rows[index] and rows[index][-1][2] == y:
                text, start, row = rows[index][-1]
                rows[index][-1] = (text + token, start, row)
            else:
                rows[index].append((token, x, y))
            x += width + space
            bottom = min(bottom, y + metrics(face)[1] * style.size)
            space = 0
    return faces, rows, y, bottom
