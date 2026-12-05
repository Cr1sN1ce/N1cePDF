"""Source-aware reconstruction for contiguous, safely editable PDF pages."""
from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass, replace

import pikepdf
import pypdfium2 as pdfium

from ..core.pdfium_lock import PDFIUM_LOCK
from .flow_annotations import _widget_limitations
from .geometry import rects_intersect
from .pdfium_edit import EditRefused, _open_page, graft_page
from .structured_text import Grid, Paragraph, StyleSpan, Table, reconstructed_paragraphs
from .text_inventory import character_inventory

_MARKER = "https://n1cepdf.invalid/source-annotation/"


@dataclass(frozen=True)
class DocumentImage:
    data: bytes
    width: int
    height: int


@dataclass(frozen=True)
class EditablePage:
    nodes: tuple


@dataclass(frozen=True)
class DocumentSection:
    start: int
    pages: tuple[EditablePage, ...]
    source: bytes


def _letters(value):
    return Counter(ch for ch in value if not ch.isspace())


def _node_spans(node):
    if isinstance(node, Paragraph):
        return node.spans
    if isinstance(node, Table):
        return tuple(span for row in node.cells for cell in row for span in cell)
    return ()


def _page_images(objects, content, nodes):
    result = []
    for info in content.objects:
        if info.kind != "image":
            continue
        l, b, r, t = info.bbox
        width, height = round((r - l) * 96 / 72), round((t - b) * 96 / 72)
        if min(width, height) < 1 or max(width, height) > 4096:
            raise EditRefused("image dimensions are outside the supported bounds")
        if any(rects_intersect(info.bbox, span.source.bbox, 1)
               for node in nodes for span in _node_spans(node)):
            raise EditRefused("an image overlaps the main text")
        obj = objects[info.index]
        matrix = obj.get_matrix()
        if abs(matrix.b) > .1 or abs(matrix.c) > .1 or matrix.a <= 0 or matrix.d <= 0:
            raise EditRefused("a rotated, skewed or flipped image requires Original Layout")
        try:
            bitmap = obj.get_bitmap(render=True, scale_to_original=False)
            try:
                with bitmap.to_pil().convert("RGBA") as image:
                    buffer = io.BytesIO()
                    image.save(buffer, "PNG")
            finally:
                bitmap.close()
        except (OSError, pdfium.PdfiumError) as error:
            raise EditRefused("an image could not be decoded") from error
        result.append((t, DocumentImage(buffer.getvalue(), width, height)))
    return result


def _marked_spans(nodes, annots, inventory, page):
    spans = [span for node in nodes for span in _node_spans(node)]
    edits = {}
    for index, annot in sorted(enumerate(annots), key=lambda pair: pair[1].Subtype != "/Link"):
        subtype = str(annot.get("/Subtype"))
        action = annot.get("/A")
        if ("/StructParent" in annot or "/Popup" in annot or "/IRT" in annot
                or "/Parent" in annot or "/AA" in annot
                or subtype not in ("/Link", "/Text")
                or (subtype == "/Link" and (action is None or str(action.get("/S")) != "/URI" or "/URI" not in action
                                            or "/Next" in action))):
            raise EditRefused(f"annotation {subtype} requires Original Layout")
        rect = tuple(map(float, annot.get("/Rect", ())))
        if len(rect) != 4:
            raise EditRefused(f"annotation {subtype} has no valid rectangle")
        marker = f"{_MARKER}{page}/{index}"
        choices = []
        for span in spans:
            if subtype == "/Text":
                distance = abs(span.source.bbox[3] - rect[3]) + .2 * abs(span.source.bbox[2] - rect[0])
                for word in reversed(list(re.finditer(r"\S+", span.text))):
                    choices.append((distance, span, word.start(), word.end()))
            elif rects_intersect(span.source.bbox, rect, -1):
                sources = {target for target, _, _ in span.source.targets}
                chars = "".join(ch.text for ch in inventory if ch.bounds and not ch.generated
                                and any(len(path) == 1 and path[0] in sources for path in ch.sources)
                                and rect[0] <= (ch.bounds[0] + ch.bounds[2]) / 2 <= rect[2]
                                and rect[1] <= (ch.bounds[1] + ch.bounds[3]) / 2 <= rect[3]).strip()
                if chars and span.text.count(chars) == 1:
                    start = span.text.index(chars)
                    choices.append((0, span, start, start + len(chars)))
        if subtype == "/Link" and len(choices) != 1:
            raise EditRefused("a hyperlink could not be mapped to one identifiable text range")
        for _, span, start, end in sorted(choices, key=lambda choice: choice[0]):
            current = edits.setdefault(id(span), [])
            if not any(a < end and b > start for a, b, _ in current):
                current.append((start, end, marker))
                break
        else:
            raise EditRefused(f"annotation {subtype} has no available text anchor")

    def substitute(items):
        result = []
        for span in items:
            offset = 0
            for start, end, marker in sorted(edits.get(id(span), ())):
                if start > offset:
                    result.append(replace(span, text=span.text[offset:start]))
                result.append(replace(span, text=span.text[start:end], href=marker))
                offset = end
            if offset < len(span.text):
                result.append(replace(span, text=span.text[offset:]))
        return tuple(result)

    return tuple(replace(node, spans=substitute(node.spans)) if isinstance(node, Paragraph)
                 else replace(node, cells=tuple(tuple(substitute(cell) for cell in row) for row in node.cells))
                 for node in nodes)


def document_editing_sections(renderer, source: bytes, cancel):
    """Classify each page independently and preserve a source snapshot for export."""
    index = renderer.document_text_index(cancel)
    if index is None:
        return (), {}
    sections, limitations, current = [], {}, []
    with pikepdf.open(io.BytesIO(source)) as pdf:
        if "digitally signed field" in _widget_limitations(pdf).values():
            return (), {i: "digitally signed PDF; rewriting it would invalidate the signature"
                        for i in range(len(pdf.pages))}
        for page_number, (blocks, missing, complexity) in enumerate(index):
            if cancel.is_set():
                return (), {}
            page = pdf.pages[page_number]
            annots = list(page.obj.get("/Annots", ()))
            try:
                if missing:
                    raise EditRefused(f"{sum(region.characters for region in missing)} text characters are not mapped")
                if not blocks:
                    raise EditRefused("no editable text was found")
                if "/StructParents" in page.obj or any("/StructParent" in annot for annot in annots):
                    raise EditRefused("tagged page content needs Original Layout to preserve its structure")
                content = renderer.page_content(page_number)
                images_only = all(obj.kind in ("text", "image") for obj in content.objects)
                nodes = reconstructed_paragraphs([(blocks, (), False if images_only else complexity)])
                with PDFIUM_LOCK, pdfium.PdfDocument(source) as native:
                    with _open_page(native, page_number) as (obj, text, objects):
                        targets = {target for block in blocks for target, _, _ in block.targets}
                        inventory = character_inventory(obj, text, targets)
                        actual = _letters("".join(ch.text for ch in inventory if not ch.generated))
                        extracted = _letters("".join(span.text for node in nodes for span in _node_spans(node)))
                        if actual != extracted:
                            raise EditRefused(f"text coverage differs ({sum(actual.values())} source, "
                                              f"{sum(extracted.values())} reconstructed characters)")
                        images = _page_images(objects, content, nodes)
                if annots:
                    # Place links first so a nearby note cannot claim the linked words.
                    nodes = _marked_spans(nodes, annots, inventory, page_number)
                if images:
                    ordered = []
                    images.sort(key=lambda item: -item[0])
                    for node in nodes:
                        top = max(span.source.bbox[3] for span in _node_spans(node))
                        while images and images[0][0] > top:
                            ordered.append(images.pop(0)[1])
                        ordered.append(node)
                    nodes = (*ordered, *(image for _, image in images))
                current.append(EditablePage(tuple(nodes)))
            except (EditRefused, ValueError, TypeError, AttributeError, pikepdf.PdfError) as error:
                if current:
                    sections.append(DocumentSection(page_number - len(current), tuple(current), source))
                    current = []
                limitations[page_number] = str(error)
        if current:
            sections.append(DocumentSection(len(index) - len(current), tuple(current), source))
    return tuple(sections), limitations


def compose_section(section, printed_path, output_path):
    """Graft new page content and transplant the original annotation payloads."""
    with pikepdf.open(io.BytesIO(section.source)) as pdf, pikepdf.open(printed_path) as rendered:
        start, old_count, new_count = section.start, len(section.pages), len(rendered.pages)
        if old_count > new_count and any(key in pdf.Root for key in ("/Outlines", "/Dests", "/Names", "/OpenAction",
                                                                    "/StructTreeRoot", "/AcroForm")):
            raise EditRefused("This section cannot release pages because the PDF has page references.")
        saved = {f"{_MARKER}{page}/{i}": annot
                 for page in range(start, start + old_count)
                 for i, annot in enumerate(pdf.pages[page].obj.get("/Annots", ()))}
        found = {}
        for i, page in enumerate(rendered.pages):
            for link in page.obj.get("/Annots", ()):
                marker = str(link.get("/A", {}).get("/URI", ""))
                if marker in saved:
                    found.setdefault(marker, []).append((i, tuple(map(float, link.Rect))))
        if set(saved) != set(found):
            raise EditRefused("An annotation lost its text anchor. Restore the marked text before saving.")
        if old_count > new_count:
            removed = {pdf.pages[i].obj.objgen for i in range(start + new_count, start + old_count)}
            for obj in pdf.objects:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                for key in ("/Dest", "/D"):
                    dest = obj.get(key)
                    if isinstance(dest, pikepdf.Array) and len(dest) and isinstance(dest[0], pikepdf.Dictionary):
                        if dest[0].objgen in removed:
                            raise EditRefused("An existing link points to a page that would be removed.")
        with open(printed_path, "rb") as stream:
            data = stream.read()
        for i, page in enumerate(rendered.pages):
            offset = start + i
            if i >= old_count:
                pdf.pages.insert(offset, page)
                target = pdf.pages[offset]
            else:
                target = pdf.pages[offset]
                # Keep the page object to preserve existing destinations.
                graft_page(pdf, offset, data, source_page=i)
                target.obj.MediaBox = pikepdf.Array(page.mediabox)
                target.obj.CropBox = pikepdf.Array(page.cropbox)
                target.obj.Rotate = 0
            if "/Annots" in target.obj:
                del target.obj["/Annots"]
        for i in reversed(range(start + new_count, start + old_count)):
            del pdf.pages[i]
        for marker, regions in found.items():
            original = saved[marker]
            is_note = original.Subtype == "/Text"
            by_page = {}
            for i, rect in regions[:1] if is_note else regions:
                by_page.setdefault(i, []).append(rect)
            for ordinal, (i, rects) in enumerate(by_page.items()):
                annot = original if ordinal == 0 else pdf.make_indirect(pikepdf.Dictionary(original))
                target = pdf.pages[start + i].obj
                l, b, r, t = (min(v[0] for v in rects), min(v[1] for v in rects),
                              max(v[2] for v in rects), max(v[3] for v in rects))
                if is_note:
                    a, c, d, e = map(float, original.Rect)
                    l, b, r = r + 2, t - (e - c), r + 2 + d - a
                else:
                    annot.QuadPoints = pikepdf.Array(v for x0, y0, x1, y1 in rects
                                                     for v in (x0, y1, x1, y1, x0, y0, x1, y0))
                annot.Rect = pikepdf.Array((l, b, r, t))
                annot.P = target
                if ordinal and "/NM" in annot:
                    del annot["/NM"]
                if "/Annots" not in target:
                    target.Annots = pikepdf.Array()
                target.Annots.append(annot)
        pdf.save(output_path)
