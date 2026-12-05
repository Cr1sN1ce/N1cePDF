"""Move page annotations while retaining their PDF object identity and actions."""
from __future__ import annotations

from dataclasses import dataclass

import pikepdf

from .geometry import Rect, normalize_rect, rects_intersect
from .objects import EditObject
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
    pending: EditObject | None = None
    limitation: str = ""


@dataclass(frozen=True)
class AnnotationMove:
    band: AnnotationBand
    page_offset: int
    dy: float
    rect: Rect | None = None
    quads: tuple[float, ...] = ()
    duplicate: bool = False


def _widget_limitations(pdf: pikepdf.Pdf) -> dict:
    form = pdf.Root.get("/AcroForm")
    if form is None or "/XFA" in form:
        return {}
    reasons = {}
    seen = set()
    stack = [(field, None, None, None) for field in form.get("/Fields", ())]
    while stack:
        field, inherited_type, inherited_value, parent = stack.pop()
        if not isinstance(field, pikepdf.Dictionary) or not field.is_indirect or field.objgen in seen:
            continue
        reference = field.get("/Parent")
        if parent is not None and (reference is None or reference.objgen != parent):
            continue
        seen.add(field.objgen)
        field_type = field.get("/FT", inherited_type)
        value = field.get("/V", inherited_value)
        if field.get("/Subtype") == "/Widget":
            if str(field_type) == "/Sig":
                reasons[field.objgen] = "" if value is None else "digitally signed field"
            elif str(field_type) in ("/Tx", "/Btn", "/Ch"):
                reasons[field.objgen] = ""
            else:
                reasons[field.objgen] = f"unsupported form field {field_type}"
        stack.extend((kid, field_type, value, field.objgen) for kid in field.get("/Kids", ()))
    return reasons


def _parent_tree_entries(pdf):
    root = pdf.Root.get("/StructTreeRoot")
    tree = root.get("/ParentTree") if root is not None else None
    entries, visited = {}, set()
    nodes = [tree] if isinstance(tree, pikepdf.Dictionary) else []
    while nodes:
        node = nodes.pop()
        if not isinstance(node, pikepdf.Dictionary):
            return {}
        if node.is_indirect:
            if node.objgen in visited:
                return {}
            visited.add(node.objgen)
        numbers = node.get("/Nums", ())
        if len(numbers) % 2:
            return {}
        for i in range(0, len(numbers), 2):
            key = numbers[i]
            if not isinstance(key, int) or key in entries:
                return {}
            entries[key] = numbers[i + 1]
        nodes.extend(node.get("/Kids", ()))
    return entries


def _tagged_reference(entries, annot, page):
    number = annot.get("/StructParent")
    owner = entries.get(number) if isinstance(number, int) else None
    if not isinstance(owner, pikepdf.Dictionary) or not annot.is_indirect:
        return None
    children = owner.get("/K")
    siblings = list(children) if isinstance(children, pikepdf.Array) else [children]
    refs = []
    for child in siblings:
        if not isinstance(child, pikepdf.Dictionary) or child.get("/Type") != "/OBJR":
            continue
        obj = child.get("/Obj")
        if isinstance(obj, pikepdf.Dictionary) and obj.is_indirect and obj.objgen == annot.objgen:
            refs.append(child)
    if len(refs) != 1:
        return None
    reference = refs[0]
    previous_page = reference.get("/Pg", owner.get("/Pg"))
    if previous_page is not None and (not isinstance(previous_page, pikepdf.Dictionary)
                                      or previous_page.objgen != page.objgen):
        return None
    return reference


def annotation_bands(pdf: pikepdf.Pdf, page: pikepdf.Page) -> tuple[AnnotationBand, ...]:
    entries = list(page.obj.get("/Annots", ()))
    widgets = _widget_limitations(pdf)
    tag_entries = _parent_tree_entries(pdf) if any("/StructParent" in obj for obj in entries) else {}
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
        limitations = ["related comment or popup is on a different page"] if group & related_elsewhere else []
        for j in sorted(group):
            obj = entries[j]
            kind = str(obj.get("/Subtype"))
            rect = obj.get("/Rect")
            if rect is None or len(rect) != 4:
                limitations.append(f"{kind} has no valid rectangle")
                continue
            bbox = normalize_rect(tuple(map(float, rect)))
            (popup_bounds if kind == "/Popup" else bounds).append(bbox)
            if kind == "/Link":
                links.append(bbox)
            if kind == "/Widget":
                reason = widgets.get(obj.objgen, "widget is outside the supported AcroForm field tree")
                if reason:
                    limitations.append(reason)
            elif kind not in _MOVABLE:
                limitations.append(f"unsupported annotation {kind}")
            if "/StructParent" in obj and _tagged_reference(tag_entries, obj, page.obj) is None:
                limitations.append(f"{kind} tag has no matching ParentTree object reference")
        rects = bounds or popup_bounds
        if rects:
            bbox = (min(r[0] for r in rects), min(r[1] for r in rects),
                    max(r[2] for r in rects), max(r[3] for r in rects))
            bands.append(AnnotationBand(tuple(sorted(group)), bbox, tuple(links), not limitations,
                                        limitation="; ".join(dict.fromkeys(limitations))))
    return tuple(bands)


def touches_flow(band, boxes):
    return any(rects_intersect(band.bbox, rect, -2) for rect in boxes)


def page_marked_ids(page):
    properties = page.Resources.get("/Properties", {})
    result = set()
    for args, operator in pikepdf.parse_content_stream(page):
        if str(operator) != "BDC" or len(args) != 2:
            continue
        item = args[1]
        if isinstance(item, pikepdf.Name):
            item = properties.get(str(item))
        if isinstance(item, pikepdf.Dictionary) and "/MCID" in item:
            result.add(int(item.MCID))
    return result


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
    moves = tuple(move for move in moves if move.band.indexes and
                  (move.dy or move.page_offset or move.rect is not None or move.duplicate))
    if not moves:
        return []
    source = pdf.pages[page].obj
    annots = list(source.get("/Annots", ()))
    removed = set()
    destinations = {}
    changes = []
    tag_entries = _parent_tree_entries(pdf) if any("/StructParent" in a for a in annots) else {}
    for move in moves:
        if not move.band.movable:
            kinds = ", ".join(dict.fromkeys(str(annots[i].get("/Subtype", "/Unknown")) for i in move.band.indexes))
            raise EditRefused(f"Page {page + 1}, {kinds}: {move.band.limitation or 'movement is unsupported'}.")
        dest = pdf.pages[page + move.page_offset].obj
        moved_popups = set()
        for index in move.band.indexes:
            obj = annots[index]
            if "/StructParent" in obj:
                reference = _tagged_reference(tag_entries, obj, source)
                if reference is None or move.duplicate:
                    reason = "splitting a tagged annotation needs a separate structure entry" if move.duplicate else "invalid ParentTree reference"
                    raise EditRefused(f"Page {page + 1}, {obj.Subtype}: {reason}.")
                if move.page_offset:
                    changes.append((reference, "/Pg", reference.get("/Pg"), dest))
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

