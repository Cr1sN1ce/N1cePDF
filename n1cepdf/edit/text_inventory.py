"""Character inventory for a PDF page, including text outside editable sources."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass

import pypdfium2.raw as raw

from .geometry import Rect


@dataclass(frozen=True)
class CharacterSpan:
    index: int
    text: str
    bounds: Rect | None
    origin: tuple[float, float] | None
    sources: tuple[tuple[int, ...], ...]
    editable: bool
    generated: bool
    angle: float
    size: float


@dataclass(frozen=True)
class UnmappedText:
    text: str
    bounds: Rect | None
    characters: int
    sources: tuple[tuple[int, ...], ...] = ()


def character_inventory(page, text_page, editable: set[int]) -> tuple[CharacterSpan, ...]:
    paths = {}

    def visit(count, get, parent=(), ancestors=frozenset()):
        for i in range(count):
            obj = get(i)
            if not obj:
                continue
            address = ctypes.addressof(obj.contents)
            path = (*parent, i)
            kind = raw.FPDFPageObj_GetType(obj)
            if kind == raw.FPDF_PAGEOBJ_TEXT:
                paths.setdefault(address, []).append(path)
            elif kind == raw.FPDF_PAGEOBJ_FORM and address not in ancestors and len(path) < 32:
                visit(raw.FPDFFormObj_CountObjects(obj), lambda n: raw.FPDFFormObj_GetObject(obj, n),
                      path, ancestors | {address})

    visit(raw.FPDFPage_CountObjects(page), lambda i: raw.FPDFPage_GetObject(page, i))
    result = []
    for index in range(text_page.count_chars()):
        obj = raw.FPDFText_GetTextObject(text_page, index)
        sources = tuple(paths.get(ctypes.addressof(obj.contents), ())) if obj else ()
        code = raw.FPDFText_GetUnicode(text_page, index)
        text = chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "\ufffd"
        box = raw.FS_RECTF()
        bounds = (box.left, box.bottom, box.right, box.top) if raw.FPDFText_GetLooseCharBox(text_page, index, box) else None
        x, y = ctypes.c_double(), ctypes.c_double()
        origin = (x.value, y.value) if raw.FPDFText_GetCharOrigin(text_page, index, x, y) else None
        result.append(CharacterSpan(index, text, bounds, origin, sources,
                                    len(sources) == 1 and len(sources[0]) == 1 and sources[0][0] in editable,
                                    raw.FPDFText_IsGenerated(text_page, index) == 1,
                                    float(raw.FPDFText_GetCharAngle(text_page, index)),
                                    float(raw.FPDFText_GetFontSize(text_page, index))))
    return tuple(result)


def unmapped_regions(characters: tuple[CharacterSpan, ...]) -> tuple[UnmappedText, ...]:
    groups = []
    pending = []
    for char in characters:
        if char.editable or char.text in "\r\n":
            if pending:
                groups.append(pending)
                pending = []
        elif not char.generated or pending:
            if not char.generated and pending:
                previous = next((item for item in reversed(pending) if not item.generated), None)
                if previous and (previous.sources != char.sources or (
                        previous.origin and char.origin
                        and abs(previous.origin[1] - char.origin[1]) > max(1, char.size * .6))):
                    groups.append(pending)
                    pending = []
            pending.append(char)
    if pending:
        groups.append(pending)
    regions = []
    for group in groups:
        text = "".join(char.text for char in group).strip()
        if not text:
            continue
        boxes = [char.bounds for char in group if not char.generated and char.bounds is not None]
        bounds = (min(r[0] for r in boxes), min(r[1] for r in boxes),
                  max(r[2] for r in boxes), max(r[3] for r in boxes)) if boxes else None
        sources = tuple(dict.fromkeys(path for char in group if not char.generated for path in char.sources))
        regions.append(UnmappedText(text, bounds, sum(not char.generated for char in group), sources))
    return tuple(regions)
