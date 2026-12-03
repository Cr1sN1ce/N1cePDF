"""Move page annotations while retaining their PDF object identity and actions."""
from __future__ import annotations

from dataclasses import dataclass

import pikepdf

from .geometry import Rect, normalize_rect
from .objects import Comment, Ink, Markup
from .pdfium_edit import EditRefused

_MOVABLE = {
    "/Link", "/Text", "/FreeText", "/Highlight", "/Underline", "/StrikeOut", "/Squiggly",
    "/Ink", "/Line", "/Square", "/Circle", "/Polygon", "/PolyLine", "/Stamp", "/Caret",
    "/Popup",
}
_POINT_ARRAYS = ("/Rect", "/QuadPoints", "/Vertices", "/L", "/CL")
_STROKE_ARRAYS = ("/InkList", "/Path")


@dataclass(frozen=True)
class AnnotationBand:
    indexes: tuple[int, ...]
    bbox: Rect
    links: tuple[Rect, ...]
    movable: bool
    pending: Comment | Ink | Markup | None = None


@dataclass(frozen=True)
class AnnotationMove:
    band: AnnotationBand
    page_offset: int
    dy: float
    rect: Rect | None = None
    quads: tuple[float, ...] = ()
    duplicate: bool = False


def _movable_widgets(pdf: pikepdf.Pdf) -> set:
    form = pdf.Root.get("/AcroForm")
    if form is None or "/XFA" in form:
        return set()
    allowed = set()
    seen = set()
    stack = [(field, None, None) for field in form.get("/Fields", ())]
    while stack:
        field, inherited_type, parent = stack.pop()
        if not isinstance(field, pikepdf.Dictionary) or not field.is_indirect or field.objgen in seen:
            continue
        reference = field.get("/Parent")
        if parent is not None and (reference is None or reference.objgen != parent):
            continue
        seen.add(field.objgen)
        field_type = field.get("/FT", inherited_type)
        if str(field_type) in ("/Tx", "/Btn", "/Ch") and field.get("/Subtype") == "/Widget":
            allowed.add(field.objgen)
        stack.extend((kid, field_type, field.objgen) for kid in field.get("/Kids", ()))
    return allowed


def annotation_bands(pdf: pikepdf.Pdf, page: pikepdf.Page) -> tuple[AnnotationBand, ...]:
    entries = list(page.obj.get("/Annots", ()))
    widgets = _movable_widgets(pdf)
    by_ref = {obj.objgen: i for i, obj in enumerate(entries) if obj.is_indirect}
    neighbors = [set() for _ in entries]
    related_elsewhere = set()
    for i, obj in enumerate(entries):
        for key in ("/Popup", "/Parent", "/IRT"):
            # A widget's parent is its field, which may own widgets on several pages.
            if key == "/Parent" and obj.get("/Subtype") == "/Widget":
                continue
            related = obj.get(key)
            j = by_ref.get(related.objgen) if isinstance(related, pikepdf.Dictionary) else None
            if j is not None:
                neighbors[i].add(j)
                neighbors[j].add(i)
            elif key in ("/Parent", "/IRT") and related is not None:
                related_elsewhere.add(i)

    bands = []
    seen = set()
    for i in range(len(entries)):
        if i in seen:
            continue
        stack = [i]
        group = set()
        while stack:
            j = stack.pop()
            if j not in group:
                group.add(j)
                stack.extend(neighbors[j] - group)
        seen.update(group)
        bounds, popup_bounds, links = [], [], []
        movable = not bool(group & related_elsewhere)
        for j in sorted(group):
            obj = entries[j]
            kind = str(obj.get("/Subtype"))
            rect = obj.get("/Rect")
            if rect is None or len(rect) != 4:
                movable = False
                continue
            bbox = normalize_rect(tuple(map(float, rect)))
            (popup_bounds if kind == "/Popup" else bounds).append(bbox)
            if kind == "/Link":
                links.append(bbox)
            if (kind not in _MOVABLE and obj.objgen not in widgets) or "/StructParent" in obj:
                movable = False
        rects = bounds or popup_bounds
        if rects:
            bbox = (min(r[0] for r in rects), min(r[1] for r in rects),
                    max(r[2] for r in rects), max(r[3] for r in rects))
            bands.append(AnnotationBand(tuple(sorted(group)), bbox, tuple(links), movable))
    return tuple(bands)


def _translated(array, dy):
    if len(array) % 2:
        raise EditRefused("An annotation has invalid point coordinates.")
    return pikepdf.Array(float(value) + (dy if j % 2 else 0) for j, value in enumerate(array))


def _markup_appearance(pdf, obj, move):
    from .writer import _f, _form

    kind = str(obj.Subtype)
    fill = kind == "/Highlight"
    color = [float(value) for value in obj.get("/C", [1, 1, 0])]
    operator = {1: "g", 3: "rg", 4: "k"}.get(len(color))
    if operator is None:
        color, operator = [1, 1, 0], "rg"
    ops = ["/GS gs " + " ".join(_f(value) for value in color) + " " + (operator if fill else operator.upper())]
    for i in range(0, len(move.quads), 8):
        l, t, r, _, _, b, _, _ = move.quads[i:i + 8]
        if fill:
            ops.append(f"{_f(l)} {_f(b)} {_f(r-l)} {_f(t-b)} re f")
        elif kind == "/Squiggly":
            y = b + .8
            ops.append(f"0.8 w {_f(l)} {_f(y)} m")
            n = 1
            while l + n * 2 < r:
                ops.append(f"{_f(l + n*2)} {_f(y + n%2)} l")
                n += 1
            ops.append(f"{_f(r)} {_f(y)} l S")
        else:
            y = (t + b) / 2 if kind == "/StrikeOut" else b + .8
            ops.append(f"1 w {_f(l)} {_f(y)} m {_f(r)} {_f(y)} l S")
    return pikepdf.Dictionary(N=_form(pdf, move.rect, "\n".join(ops), blend_multiply=fill,
                                      alpha=float(obj.get("/CA", 1))))


def move_annotations(pdf: pikepdf.Pdf, page: int, moves: tuple[AnnotationMove, ...]):
    """Apply after continuation pages are inserted. Return exact prior values for undo."""
    moves = tuple(move for move in moves if move.band.indexes)
    if not moves:
        return []
    source = pdf.pages[page].obj
    annots = list(source.get("/Annots", ()))
    removed = set()
    destinations = {}
    changes = []
    for move in moves:
        if not move.band.movable:
            raise EditRefused("A signature field, unsupported widget, tagged annotation or related comment cannot be moved safely.")
        dest = pdf.pages[page + move.page_offset].obj
        moved_popups = set()
        for index in move.band.indexes:
            obj = annots[index]
            if move.duplicate:
                obj = pdf.make_indirect(pikepdf.Dictionary(obj))
                if "/NM" in obj:
                    del obj["/NM"]
            if move.page_offset or move.duplicate:
                if not move.duplicate:
                    removed.add(index)
                destinations.setdefault(move.page_offset, []).append((index, obj))
            related = obj.get("/Popup")
            candidates = [obj]
            if isinstance(related, pikepdf.Dictionary) and not any(
                    related.is_indirect and related.objgen == annots[j].objgen for j in move.band.indexes):
                if not related.is_indirect or related.objgen not in moved_popups:
                    candidates.append(related)
                    moved_popups.add(related.objgen)
            for annot in candidates:
                if move.rect is not None:
                    for key, coords in (("/Rect", move.rect), ("/QuadPoints", move.quads)):
                        changes.append((annot, key, annot.get(key), pikepdf.Array(coords)))
                    if str(annot.Subtype) in ("/Highlight", "/Underline", "/StrikeOut", "/Squiggly"):
                        changes.append((annot, "/AP", annot.get("/AP"), _markup_appearance(pdf, annot, move)))
                for key in _POINT_ARRAYS:
                    if move.rect is not None and key in ("/Rect", "/QuadPoints"):
                        continue
                    if key in annot:
                        changes.append((annot, key, annot[key], _translated(annot[key], move.dy)))
                for key in _STROKE_ARRAYS:
                    if key in annot:
                        strokes = pikepdf.Array(_translated(stroke, move.dy) for stroke in annot[key])
                        changes.append((annot, key, annot[key], strokes))
                if move.page_offset or move.duplicate:
                    changes.append((annot, "/P", annot.get("/P"), dest))
    if removed:
        changes.append((source, "/Annots", source.get("/Annots"),
                        pikepdf.Array(obj for i, obj in enumerate(annots) if i not in removed)))
    for offset, items in destinations.items():
        dest = pdf.pages[page + offset].obj
        entries = list(dest.get("/Annots", ()))
        entries.extend(obj for _, obj in sorted(items))
        changes.append((dest, "/Annots", dest.get("/Annots"), pikepdf.Array(entries)))

    for obj, key, _, value in changes:
        obj[key] = value
    return changes


def restore_annotations(changes) -> None:
    for obj, key, previous, _ in reversed(changes):
        if previous is None:
            del obj[key]
        else:
            obj[key] = previous

