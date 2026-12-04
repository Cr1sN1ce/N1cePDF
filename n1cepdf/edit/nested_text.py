"""Copy-on-write replacement of an unambiguous text show inside a Form."""
from __future__ import annotations

import io

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as raw
from reportlab.pdfgen.canvas import Canvas

from ..core.pdfium_lock import locked
from .fonts import default_catalog
from .pdfium_edit import EditRefused, _open_page
from .text_inventory import character_inventory, unmapped_regions


def _ordinals(doc, page_index, path):
    result = []
    with _open_page(doc, page_index) as (page, _, _objects):
        siblings = [raw.FPDFPage_GetObject(page, i) for i in range(raw.FPDFPage_CountObjects(page))]
        for depth, index in enumerate(path):
            subtype = raw.FPDF_PAGEOBJ_TEXT if depth == len(path) - 1 else raw.FPDF_PAGEOBJ_FORM
            kinds = [raw.FPDFPageObj_GetType(obj) for obj in siblings]
            if not 0 <= index < len(kinds) or kinds[index] != subtype:
                raise EditRefused("The selected form text has changed.")
            result.append((kinds[:index].count(subtype), kinds.count(subtype)))
            if subtype == raw.FPDF_PAGEOBJ_FORM:
                form = siblings[index]
                siblings = [raw.FPDFFormObj_GetObject(form, i) for i in range(raw.FPDFFormObj_CountObjects(form))]
    return result


def _inventory(doc, page):
    with _open_page(doc, page) as (obj, text_page, _):
        return character_inventory(obj, text_page, set())


def _unicode_show(pdf, resources, prefix, value):
    font_state = next((operands for operands, operator in reversed(prefix) if str(operator) == "Tf"), None)
    if font_state is None:
        raise EditRefused("The original form font size could not be identified.")
    local = pikepdf.Dictionary(resources.get("/Font", pikepdf.Dictionary()))
    original = local.get(str(font_state[0]), {})
    name = str(original.get("/BaseFont", "")).lower()
    face, missing, _ = default_catalog().resolve("DejaVu Sans", "bold" in name,
                                                 "italic" in name or "oblique" in name, value)
    if face is None or missing:
        raise EditRefused("A replacement font does not cover this text.")
    buffer = io.BytesIO()
    writer = Canvas(buffer)
    writer.setFont(face.rl_name, float(font_state[1]))
    writer.drawString(0, 0, value)
    writer.save()
    result = []
    aliases = {}
    with pikepdf.open(buffer) as donor:
        source = donor.pages[0]
        selected = None
        for operands, operator in pikepdf.parse_content_stream(source):
            if str(operator) == "Tf":
                selected = operands[0]
            elif str(operator) == "Tj" and selected is not None:
                if selected not in aliases:
                    n = 0
                    while (alias := f"/N1ceFont{n}") in local:
                        n += 1
                    local[alias] = pdf.copy_foreign(source.Resources.Font[selected])
                    aliases[selected] = pikepdf.Name(alias)
                result.append(pikepdf.ContentStreamInstruction([aliases[selected], font_state[1]], pikepdf.Operator("Tf")))
                result.append(pikepdf.ContentStreamInstruction([pikepdf.String(bytes(operands[0]))], operator))
    if not result:
        raise EditRefused("The replacement font produced no text operators.")
    resources.Font = local
    result.append(pikepdf.ContentStreamInstruction(list(font_state), pikepdf.Operator("Tf")))
    return result


def _rewrite(pdf, stream, inherited, route, value):
    instructions = list(pikepdf.parse_content_stream(stream))
    resources = pikepdf.Dictionary(stream.get("/Resources", inherited))
    position, count = route[0]
    if len(route) == 1:
        shows = [i for i, (_, op) in enumerate(instructions) if str(op) in ("Tj", "TJ", "'", '"')]
        if len(shows) != count:
            raise EditRefused("The form's text operators cannot be mapped safely.")
        i = shows[position]
        operands, operator = instructions[i]
        kind = str(operator)
        if kind == "TJ" and value.isascii():
            # Retain the author's kerning between fragments of comparable length.
            original = list(operands[0])
            lengths = [len(bytes(item)) for item in original if isinstance(item, pikepdf.String)]
            if sum(lengths) == len(value):
                start = 0
                replacement = []
                for item in original:
                    if isinstance(item, pikepdf.String):
                        size = len(bytes(item))
                        replacement.append(pikepdf.String(value[start:start + size]))
                        start += size
                    else:
                        replacement.append(item)
                instructions[i] = pikepdf.ContentStreamInstruction([pikepdf.Array(replacement)], operator)
                return pikepdf.unparse_content_stream(instructions), resources
        if value.isascii():
            args = list(operands[:-1]) if kind != "TJ" else []
            instructions[i] = pikepdf.ContentStreamInstruction(
                [*args, pikepdf.String(value)], pikepdf.Operator("Tj") if kind == "TJ" else operator)
        else:
            prefix = []
            if kind == '"':
                prefix.extend((pikepdf.ContentStreamInstruction([operands[0]], pikepdf.Operator("Tw")),
                               pikepdf.ContentStreamInstruction([operands[1]], pikepdf.Operator("Tc"))))
            if kind in ("'", '"'):
                prefix.append(pikepdf.ContentStreamInstruction([], pikepdf.Operator("T*")))
            instructions[i:i + 1] = [*prefix, *_unicode_show(pdf, resources, instructions[:i], value)]
    else:
        xobjects = pikepdf.Dictionary(resources.get("/XObject", pikepdf.Dictionary()))
        forms = [(i, args[0]) for i, (args, op) in enumerate(instructions)
                 if str(op) == "Do" and str(xobjects.get(str(args[0]), {}).get("/Subtype")) == "/Form"]
        if len(forms) != count:
            raise EditRefused("The form invocation cannot be mapped safely.")
        i, name = forms[position]
        original = xobjects[name]
        data, local = _rewrite(pdf, original, resources, route[1:], value)
        clone = pdf.make_stream(data)
        for key, obj in original.items():
            if key not in ("/Length", "/Filter", "/DecodeParms", "/Resources"):
                clone[key] = obj
        clone.Resources = local
        n = 0
        while (alias := f"/N1ceForm{n}") in xobjects:
            n += 1
        xobjects[alias] = clone
        resources.XObject = xobjects
        instructions[i] = pikepdf.ContentStreamInstruction([pikepdf.Name(alias)], pikepdf.Operator("Do"))
    return pikepdf.unparse_content_stream(instructions), resources


@locked
def replace_form_text(data: bytes, page: int, region, value: str) -> bytes:
    if len(region.sources) != 1 or len(path := region.sources[0]) < 2:
        raise EditRefused("This text occurrence cannot be isolated.")
    if not value.strip() or any(ord(char) < 32 for char in value):
        raise EditRefused("This form edit requires a nonempty single line.")
    with pdfium.PdfDocument(data) as doc:
        before = unmapped_regions(_inventory(doc, page))
        active = [item for item in before if item.sources == (path,)]
        if len(active) != 1 or active[0].text != region.text or active[0].bounds != region.bounds:
            raise EditRefused("The form text has changed or spans multiple text regions.")
        route = _ordinals(doc, page, path)
    with pikepdf.open(io.BytesIO(data)) as pdf:
        target = pdf.pages[page]
        ops, resources = _rewrite(pdf, target, target.Resources, route, value)
        target.obj.Contents = pdf.make_stream(ops)
        target.obj.Resources = resources
        buffer = io.BytesIO()
        pdf.save(buffer)
    output = buffer.getvalue()
    with pdfium.PdfDocument(output) as doc:
        after = unmapped_regions(_inventory(doc, page))
    expected = [(item.sources, value.strip() if item.sources == (path,) else item.text) for item in before]
    if [(item.sources, item.text) for item in after] != expected:
        raise EditRefused("The form font rejected the replacement or adjacent text changed.")
    for old, new in zip(before, after):
        if old.sources != (path,) and old.bounds and new.bounds and any(
                abs(a - b) > .1 for a, b in zip(old.bounds, new.bounds)):
            raise EditRefused("The replacement would move adjacent text.")
    return output
