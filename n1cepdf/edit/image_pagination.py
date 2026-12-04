"""Restore image-created continuation pages from their current PDF objects."""
from __future__ import annotations

import hashlib
import io
import math
from uuid import uuid4

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as raw

from . import pdfium_edit as pe
from .commands import ContentSwap
from .flow_annotations import AnnotationBand, AnnotationMove, _markup_appearance, move_annotations, restore_annotations
from .flow_merge import import_page_operators
from .image_recovery import _hash as _text_hash, _normalized
from .session import TextStyle
from .writer import append_replacement_text

_MARKER = "/N1ceImageContinuation"


def _content(page):
    instructions = list(pikepdf.parse_content_stream(page))
    if any(not isinstance(op, pikepdf.ContentStreamInstruction) for op in instructions):
        raise pe.EditRefused("An inline image prevents restoring this continuation safely.")
    return instructions


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _page_hash(page):
    return _hash(pikepdf.unparse_content_stream(_content(page)))


def _annot_hash(annot):
    # Page and field references may be renumbered when the PDF is saved.
    def value(obj):
        if isinstance(obj, pikepdf.Array):
            return tuple(value(item) for item in obj)
        try:
            return round(float(obj), 5)
        except (ValueError, TypeError):
            return str(obj)

    values = tuple(value(annot.get(key, "")) for key in
                   ("/Subtype", "/Rect", "/QuadPoints", "/Vertices", "/L", "/CL",
                    "/InkList", "/Path", "/NM", "/Contents"))
    return _hash(repr(values).encode("utf-8"))


def pagination_record(pdf, page, groups, moves, original_annots):
    if any(move.band.pending is not None for move in moves):
        return None
    count = len(groups) - 1
    token = uuid4().hex
    try:
        hashes = [_page_hash(pdf.pages[page + offset]) for offset in range(count + 1)]
    except pe.EditRefused:
        return None
    addresses = {obj.objgen: (offset, index)
                 for offset in range(count + 1)
                 for index, obj in enumerate(pdf.pages[page + offset].obj.get("/Annots", ())) if obj.is_indirect}
    if any(not obj.is_indirect or obj.objgen not in addresses for obj, *_ in original_annots):
        return None
    for offset in range(1, count + 1):
        pdf.pages[page + offset].obj[_MARKER] = pikepdf.String(f"{token}:{offset}")
    shifts = {index: move.dy for move in moves if not move.duplicate for index in move.band.indexes}
    originals = {obj.objgen for obj, *_ in original_annots}
    copies = [[offset, index, _annot_hash(obj)]
              for offset in range(count + 1)
              for index, obj in enumerate(pdf.pages[page + offset].obj.get("/Annots", ()))
              if obj.objgen not in originals]
    if len(copies) != sum(len(move.band.indexes) for move in moves if move.duplicate):
        return None
    return {
        "kind": "pagination", "token": token,
        "hashes": hashes,
        "shifts": [group[0][1] if group else 0 for group in groups],
        "translated": [[obj.kind, obj.bbox[0], obj.bbox[1] + dy, obj.bbox[2], obj.bbox[3] + dy]
                       for obj, dy in groups[0]],
        "annots": [[*addresses[obj.objgen], shifts.get(i, 0), _annot_hash(obj), had_page, *geometry]
                   for i, (obj, had_page, *geometry) in enumerate(original_annots)],
        "copies": copies,
    }


def annotation_origins(pdf, page, moves):
    anchored = {index for move in moves if move.rect is not None for index in move.band.indexes}
    return [(obj, "/P" in obj, *([{
        "rect": list(map(float, obj.Rect)),
        "quads": list(map(float, obj.QuadPoints)) if "/QuadPoints" in obj else None,
        "appearance": "/AP" in obj,
    }] if index in anchored else []))
            for index, obj in enumerate(pdf.pages[page].obj.get("/Annots", ()))]


def _verified(pdf, page, record):
    hashes = record["hashes"]
    count = len(hashes) - 1
    if count < 0 or count > 100 or page + count >= len(pdf.pages):
        raise pe.EditRefused("The image continuation pages have changed.")
    annots = []
    for offset, digest in enumerate(hashes):
        current = pdf.pages[page + offset]
        if ((offset and str(current.obj.get(_MARKER, "")) != f"{record['token']}:{offset}")
                or _page_hash(current) != digest):
            raise pe.EditRefused("An image continuation was edited or reordered, so it cannot be removed safely.")
        annots.append(list(current.obj.get("/Annots", ())))
    copies = record.get("copies", [])
    if sum(map(len, annots)) != len(record["annots"]) + len(copies):
        raise pe.EditRefused("Annotations in the image layout have changed.")
    seen = set()
    for offset, index, dy, digest, _, *_ in record["annots"]:
        if (not 0 <= offset <= count or not 0 <= index < len(annots[offset])
                or not math.isfinite(dy) or (offset, index) in seen
                or _annot_hash(annots[offset][index]) != digest):
            raise pe.EditRefused("Annotations in the image layout have changed.")
        seen.add((offset, index))
    for offset, index, digest in copies:
        if (not 0 <= offset <= count or not 0 <= index < len(annots[offset])
                or (offset, index) in seen or _annot_hash(annots[offset][index]) != digest):
            raise pe.EditRefused("A split annotation in the image layout has changed.")
        seen.add((offset, index))
    continuation = {pdf.pages[page + i].obj.objgen for i in range(1, count + 1)}
    if continuation:
        for obj in pdf.objects:
            if not isinstance(obj, pikepdf.Dictionary):
                continue
            for field in ("/Dest", "/D"):
                dest = obj.get(field)
                if isinstance(dest, pikepdf.Array) and len(dest) and isinstance(dest[0], pikepdf.Dictionary):
                    if dest[0].objgen in continuation:
                        raise pe.EditRefused("A destination points to the continuation page.")
    return annots


def _restore_annotations(pdf, page, record, annots, changes):
    ordered = []
    groups = {}
    for offset, index, dy, _, had_page, *geometry in record["annots"]:
        obj = annots[offset][index]
        ordered.append((obj, had_page, geometry[0] if geometry else None))
        if offset or dy:
            groups.setdefault(offset, {}).setdefault(dy, []).append(index)
    for offset, items in groups.items():
        moves = tuple(AnnotationMove(AnnotationBand(tuple(indexes), (), (), True), -offset, -dy)
                      for dy, indexes in items.items())
        changes.extend(move_annotations(pdf, page + offset, moves))
    if ordered:
        parent = pdf.pages[page].obj
        changes.append((parent, "/Annots", parent.get("/Annots"), None))
        parent.Annots = pikepdf.Array(obj for obj, _, _ in ordered)
        for obj, had_page, geometry in ordered:
            if not had_page and "/P" in obj:
                changes.append((obj, "/P", obj.P, None))
                del obj["/P"]
            if geometry is not None:
                _restore_anchored_geometry(pdf, obj, geometry, changes)


def _restore_anchored_geometry(pdf, obj, geometry, changes):
    rect, quads = geometry["rect"], geometry["quads"]
    for key, coordinates in (("/Rect", rect), ("/QuadPoints", quads)):
        _set_or_remove(obj, key, pikepdf.Array(coordinates) if coordinates is not None else None, changes)
    if str(obj.Subtype) in ("/Highlight", "/Underline", "/StrikeOut", "/Squiggly"):
        appearance = None
        if geometry["appearance"]:
            points = quads or (rect[0], rect[3], rect[2], rect[3], rect[0], rect[1], rect[2], rect[1])
            ordered = []
            for i in range(0, len(points), 8):
                quad = points[i:i + 8]
                l, r = min(quad[::2]), max(quad[::2])
                b, t = min(quad[1::2]), max(quad[1::2])
                ordered.extend((l, t, r, t, l, b, r, b))
            appearance = _markup_appearance(pdf, obj, AnnotationMove(
                AnnotationBand((), (), (), True), 0, 0, tuple(rect), tuple(ordered)))
        _set_or_remove(obj, "/AP", appearance, changes)


def _set_or_remove(obj, key, value, changes):
    if value is None and key not in obj:
        return
    changes.append((obj, key, obj.get(key), value))
    if value is None:
        del obj[key]
    else:
        obj[key] = value


def restored_pagination(session, data, page, record):
    """Prepare restored PDF bytes for further layout without mutating the live document."""
    with pikepdf.open(io.BytesIO(data)) as pdf:
        _verified(pdf, page, record)
    if any(session.layer.on_page(session.doc.page_key(page + offset))
           for offset in range(1, len(record["hashes"]))):
        raise pe.EditRefused("The continuation has pending edits.")
    wrapped = record.get("wrapped_text")
    targets, lines = _locate_wrapped(data, page, wrapped) if wrapped is not None else ({}, [])
    content = session._content_of(data, page)
    shifted = []
    for kind, *bounds in record["translated"]:
        matches = [obj for obj in content.objects if obj.kind == kind and
                   max(abs(a - b) for a, b in zip(obj.bbox, bounds)) < .12]
        if len(matches) != 1 or matches[0] in shifted:
            raise pe.EditRefused("Objects at the old image position have changed.")
        shifted.append(matches[0])
    translated = data
    for offset in range(len(record["hashes"])):
        moved = tuple(shifted) if offset == 0 else ()
        remove = targets.get(offset, ())
        if moved or remove:
            current = content if offset == 0 else session._content_of(translated, page + offset)
            translated = pe.reflow_objects(translated, page + offset, current, remove, moved,
                                           -record["shifts"][0] if offset == 0 else 0)
    with pikepdf.open(io.BytesIO(translated)) as pdf:
        # Annotation positions are independent of the content translation.
        annots = [list(pdf.pages[page + offset].obj.get("/Annots", ()))
                  for offset in range(len(record["hashes"]))]
        target = pdf.pages[page]
        for offset, dy in enumerate(record["shifts"][1:], start=1):
            donor = pdf.pages[page + offset]
            operators = import_page_operators(target, donor, _content(donor))
            target.contents_add(b"q\n" + f"1 0 0 1 0 {-dy:.8f} cm\n".encode() + operators + b"\nQ\n")
        _restore_annotations(pdf, page, record, annots, [])
        for offset in reversed(range(1, len(record["hashes"]))):
            del pdf.pages[page + offset]
        output = io.BytesIO()
        pdf.save(output)
    result = output.getvalue()
    if wrapped is not None:
        style = TextStyle(**wrapped["style"])
        face, missing, _ = session.catalog.resolve(style.family, style.bold, style.italic,
                                                     " ".join(text for text, _, _ in lines))
        if face is None or missing:
            raise pe.EditRefused("The restored text font is unavailable.")
        result = append_replacement_text(result, page, lines, face, style, wrapped["opacity"])
        pe.verify_replacement_text(result, page, lines)
    return result


def _locate_wrapped(data, page, wrapped):
    targets = {}
    rows = {}
    for offset, x, y, length in wrapped["after"]:
        rows.setdefault(offset, []).append((x, y, length))
    pieces = []
    with pdfium.PdfDocument(data) as pdf:
        for offset, placements in rows.items():
            page_parts = []
            with pe._open_page(pdf, page + offset) as (_, _, objects):
                cursor = len(objects) - 1
                for x, y, length in reversed(placements):
                    value, start, matched = "", None, []
                    while cursor >= 0 and len(_normalized(value)) < length:
                        obj = objects[cursor]
                        if obj.type != raw.FPDF_PAGEOBJ_TEXT:
                            break
                        matrix = obj.get_matrix()
                        if abs(matrix.f - y) > .12:
                            break
                        start = matrix.e
                        text = obj.extract()
                        value = text + value
                        matched.append((cursor, "text", text))
                        cursor -= 1
                    if start is None or abs(start - x) > .12 or len(_normalized(value)) != length:
                        raise pe.EditRefused("Wrapped text on a continuation cannot be identified safely.")
                    targets.setdefault(offset, []).extend(matched)
                    page_parts.append(_normalized(value))
            pieces.extend(reversed(page_parts))
    value = " ".join(pieces)
    if _text_hash(value) != wrapped["hash"]:
        raise pe.EditRefused("The wrapped text has changed.")
    position = 0
    lines = []
    for x, y, length in wrapped["before"]:
        end = position + length
        lines.append((value[position:end], x, y))
        position = end + 1
    if position != len(value) + 1:
        raise pe.EditRefused("The original paragraph line breaks cannot be restored safely.")
    return targets, lines


class RestoreImagePagination(ContentSwap):
    """Undoable graft and removal of the verified continuation pages."""

    def __init__(self, session, key, data, record):
        super().__init__(session, key, data, "Restore previous image layout")
        self.record = record
        self.removed = []
        self.changes = []

    def do(self):
        doc = self.session.doc
        page = doc.index_of_key(self.key)
        annots = _verified(doc.pdf, page, self.record)
        self.changes = []
        self.removed = []
        try:
            _restore_annotations(doc.pdf, page, self.record, annots, self.changes)
            for offset in reversed(range(1, len(self.record["hashes"]))):
                removed = doc.pdf.pages[page + offset]
                del doc.pdf.pages[page + offset]
                self.removed.append((offset, removed))
            super().do()
        except Exception:
            self._restore_state(doc, page)
            raise

    def _restore_state(self, doc, page):
        for offset, removed in reversed(self.removed):
            doc.pdf.pages.insert(page + offset, removed)
        restore_annotations(self.changes)

    def undo(self):
        super().undo()
        doc = self.session.doc
        self._restore_state(doc, doc.index_of_key(self.key))
