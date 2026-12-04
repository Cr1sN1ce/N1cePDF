"""Place continuation content before the existing successor when geometry permits."""
from __future__ import annotations

import io

import pikepdf
import pypdfium2 as pdfium

from ..core.pdfium_lock import locked
from .pdfium_edit import graft_page, inspect_page, reflow_objects

_RESOURCE_OPERATORS = {
    "Tf": "/Font", "Do": "/XObject", "gs": "/ExtGState", "CS": "/ColorSpace",
    "cs": "/ColorSpace", "sh": "/Shading", "SCN": "/Pattern", "scn": "/Pattern",
    "BDC": "/Properties", "DP": "/Properties",
}


@locked
def reuse_successor(pdf: pikepdf.Pdf, inserted: int, crop, annotation_bottoms) -> tuple[bool, bool]:
    if inserted + 1 >= len(pdf.pages):
        return False, False
    prefix, target = pdf.pages[inserted], pdf.pages[inserted + 1]
    # Preserve exact page identity. Layouts with page-specific interactive or
    # structural content keep the separate continuation rather than moving it.
    if target.obj.get("/Annots") or "/StructParents" in target.obj or "/Group" in target.obj:
        return False, False
    if int(target.get("/Rotate", 0)) or any(abs(float(a) - b) > .01 for a, b in zip(target.cropbox, crop)):
        return False, False
    buffer = io.BytesIO()
    pdf.save(buffer)
    with pdfium.PdfDocument(buffer.getvalue()) as doc:
        first = inspect_page(doc, inserted).objects
        successor = inspect_page(doc, inserted + 1)
        second = successor.objects
    if not first and not annotation_bottoms:
        return False, False
    # Annotations are assigned after merging. Reserve the whole normal writing
    # area used by the prefix by placing the old page below its lowest object.
    delta = min(0, min([obj.bbox[1] for obj in first] + annotation_bottoms) - 14 - max((obj.bbox[3] for obj in second), default=0))
    moved = ()
    head = tail = None
    floor = crop[1] + 12
    cut = floor - delta
    if any(obj.bbox[1] < cut for obj in second):
        # Cut between complete vertical bands. Objects crossing the cutoff and
        # all objects alongside/below them travel together to the next page.
        while crossing := [obj.bbox[3] for obj in second if obj.bbox[1] < cut < obj.bbox[3]]:
            cut = max(crossing)
        moved = tuple(obj for obj in second if obj.bbox[1] < cut)
        kept = tuple(obj for obj in second if obj.bbox[1] >= cut)
        if not kept or any(obj.kind not in ("text", "path", "image", "form") for obj in second):
            return False, False
        shift = crop[3] - 12 - max(obj.bbox[3] for obj in moved)
        if min(obj.bbox[1] + shift for obj in moved) < floor:
            return False, False
        head = reflow_objects(buffer.getvalue(), inserted + 1, successor, (), (), 0,
                              drop=(obj.index for obj in moved))
        tail = reflow_objects(buffer.getvalue(), inserted + 1, successor, (), moved, shift,
                              drop=(obj.index for obj in kept))
    original_instructions = pikepdf.parse_content_stream(prefix)
    if any(not isinstance(instruction, pikepdf.ContentStreamInstruction) for instruction in original_instructions):
        return False, False
    if head is not None:
        graft_page(pdf, inserted + 1, head)
        target = pdf.pages[inserted + 1]
    old = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(target))
    incoming = import_page_operators(target, prefix, original_instructions)
    target.obj.Contents = pdf.make_stream(b"q\n" + incoming + b"\nQ\nq\n"
                                         + f"1 0 0 1 0 {delta:.6f} cm\n".encode()
                                         + old + b"\nQ\n")
    if tail is not None:
        with pikepdf.open(io.BytesIO(tail)) as donor:
            pdf.pages.insert(inserted + 2, donor.pages[inserted + 1])
    del pdf.pages[inserted]
    return True, tail is not None


def import_page_operators(target, prefix, original_instructions):
    """Import operators between two pages in the same PDF with private resource names."""
    resources = pikepdf.Dictionary(target.get("/Resources", pikepdf.Dictionary()))
    aliases = {}
    for category in set(_RESOURCE_OPERATORS.values()):
        incoming = prefix.get("/Resources", {}).get(category, {})
        if not incoming:
            continue
        local = pikepdf.Dictionary(resources.get(category, pikepdf.Dictionary()))
        for name, value in incoming.items():
            n = len(local)
            while (alias := f"/N1Flow{n}") in local:
                n += 1
            local[alias] = value
            aliases[category, name] = pikepdf.Name(alias)
        resources[category] = local
    instructions = []
    for instruction in original_instructions:
        args, op = instruction
        category = _RESOURCE_OPERATORS.get(str(op))
        operands = [aliases.get((category, str(arg)), arg) if isinstance(arg, pikepdf.Name) else arg for arg in args]
        instructions.append((operands, op))
    incoming = pikepdf.unparse_content_stream(instructions)
    target.obj.Resources = resources
    return incoming

