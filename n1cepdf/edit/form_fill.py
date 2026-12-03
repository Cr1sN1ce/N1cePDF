"""Fill existing AcroForm fields without replacing field or widget identities."""
from __future__ import annotations

from dataclasses import dataclass
import io
import re

import pikepdf
from reportlab.pdfgen.canvas import Canvas
from pikepdf.form import CheckboxField, ChoiceField, Form, TextField

from .fonts import default_catalog, guess_family, metrics
from .geometry import Rect, normalize_rect, point_in_rect
from .pdfium_edit import EditRefused, _import
from .undo import Command
from .writer import wrap_text


@dataclass(frozen=True)
class FieldHit:
    name: str
    rect: Rect
    kind: str
    value: str | bool
    choices: tuple[tuple[str, str], ...] = ()
    multiline: bool = False
    editable_choice: bool = False
    max_length: int | None = None



def _field_widgets(field):
    arr = [field]
    seen = set()
    while arr:
        obj = arr.pop()
        if not obj.is_indirect or obj.objgen in seen:
            continue
        seen.add(obj.objgen)
        if obj.get("/Subtype") == "/Widget":
            yield obj
        arr.extend(obj.get("/Kids", ()))

def field_at(pdf, page: int, x: float, y: float) -> FieldHit | None:
    acroform = pdf.Root.get("/AcroForm")
    if acroform is None or "/XFA" in acroform:
        return None
    for widget in reversed(list(pdf.pages[page].obj.get("/Annots", ()))):
        if widget.get("/Subtype") != "/Widget" or "/Rect" not in widget:
            continue
        if int(widget.get("/F", 0)) & (1 | 2 | 32) or len(widget.Rect) != 4:
            continue
        rect = normalize_rect(tuple(map(float, widget.Rect)))
        if not point_in_rect(x, y, rect):
            continue
        # Look up the logical field through the form tree so a shared field
        # is updated once, irrespective of which widget was clicked.
        form = Form(pdf)
        for raw in pdf.acroform.fields:
            if not widget.is_indirect or not any(a.objgen == widget.objgen for a in _field_widgets(raw.obj)):
                continue
            name = raw.fully_qualified_name
            field = form[name]
            if not isinstance(field, (TextField, CheckboxField, ChoiceField)) or field.is_read_only:
                break
            if isinstance(field, TextField):
                if field.is_password or field.is_file_select or field.is_rich_text:
                    break
                return FieldHit(name, rect, "text", field.value, multiline=field.is_multiline,
                                max_length=field.max_length)
            if isinstance(field, CheckboxField):
                return FieldHit(name, rect, "checkbox", field.checked)
            if isinstance(field.obj.get("/V"), pikepdf.Array) or int(field.flags) & (1 << 21):
                break
            options = tuple((str(o.display_value), str(o.export_value)) for o in field.options)
            return FieldHit(name, rect, "choice", field.value or "", options, editable_choice=field.allow_edit)
        raise EditRefused("This form field is read-only or its type is not supported.")
    return None



def _color(canvas, values, *, stroke=False):
    components = tuple(map(float, values))
    if len(components) == 1:
        (canvas.setStrokeGray if stroke else canvas.setFillGray)(*components)
    elif len(components) == 3:
        (canvas.setStrokeColorRGB if stroke else canvas.setFillColorRGB)(*components)
    elif len(components) == 4:
        (canvas.setStrokeColorCMYK if stroke else canvas.setFillColorCMYK)(*components)


def _text_appearance(pdf, widget, display, hit, field):
    """Embed a coverage-checked font in the widget's normal appearance."""
    l, b, r, t = normalize_rect(tuple(map(float, widget.Rect)))
    width, height = r - l, t - b
    if width <= 0 or height <= 0:
        raise EditRefused("The form field has an empty rectangle.")
    mk = widget.get("/MK", {})
    border_data = widget.get("/BS", {})
    if int(mk.get("/R", 0)) % 360:
        raise EditRefused("Rotated form controls cannot be filled with this editor.")
    font = re.search(r"/([^ ]+)\s+([\d.]+)\s+Tf", str(field.default_appearance or ""))
    family, bold, italic = guess_family(font[1] if font else "")
    face, missing, _ = default_catalog().resolve(family, bold, italic, display)
    if face is None or missing:
        raise EditRefused("No available font covers this field value.")
    size = (float(font[2]) if font else 0) or min(12.0, height - 4)
    size = max(1.0, min(size, height - 2))
    asc, desc = metrics(face)
    border = float(border_data.get("/W", 1)) if "/BC" in mk else 0.0
    pad = max(2.0, border + 1)
    data = io.BytesIO()
    canvas = Canvas(data, pagesize=(width, height))
    if "/BG" in mk:
        _color(canvas, mk["/BG"])
        canvas.rect(0, 0, width, height, fill=1, stroke=0)
    if border > 0:
        _color(canvas, mk["/BC"], stroke=True)
        canvas.setLineWidth(border)
        canvas.rect(border / 2, border / 2, max(0, width - border), max(0, height - border), stroke=1, fill=0)
    path = canvas.beginPath()
    path.rect(pad, pad, max(0, width - 2 * pad), max(0, height - 2 * pad))
    canvas.clipPath(path, stroke=0)
    default = str(field.default_appearance or "")
    da_color = re.search(r"((?:-?[\d.]+\s+){1,4})(?:g|rg|k)", default)
    _color(canvas, da_color[1].split() if da_color else (0,))
    canvas.setFont(face.rl_name, size)
    lines = (wrap_text(display, face.rl_name, size, width - 2 * pad) if hit.multiline else [display])
    y = height - pad - asc * size if hit.multiline else (height - (asc + desc) * size) / 2
    for line in lines:
        if y + asc * size < pad:
            break
        align = int(field.quadding or 0)
        if align == 1:
            canvas.drawCentredString(width / 2, y, line)
        elif align == 2:
            canvas.drawRightString(width - pad, y, line)
        else:
            canvas.drawString(pad, y, line)
        y -= size * 1.2
    canvas.showPage()
    canvas.save()
    with pikepdf.open(io.BytesIO(data.getvalue())) as generated:
        form = generated.pages[0].as_form_xobject()
        normal = _import(pdf, generated, form)
    return pikepdf.Dictionary(N=normal)

def _snapshot(objects):
    values = []
    for obj, keys in objects:
        for key in keys:
            value = obj.get(key)
            if key == "/AP" and isinstance(value, pikepdf.Dictionary):
                value = pikepdf.Dictionary(value)
            values.append((obj, key, value))
    return values


def _restore(values):
    for obj, key, value in values:
        if value is None:
            if key in obj:
                del obj[key]
        else:
            obj[key] = value


class FillField(Command):
    structural = True
    text = "Fill form field"

    def __init__(self, doc, hit: FieldHit, value: str | bool):
        self.doc, self.hit, self.value = doc, hit, value
        self.before = self.after = None

    def do(self):
        if self.after is not None:
            _restore(self.after)
            return
        pdf = self.doc.pdf
        form = Form(pdf)
        field = form[self.hit.name]
        if field.is_read_only:
            raise EditRefused("This form field is read-only.")
        raw_fields = pdf.acroform.get_fields_with_qualified_name(self.hit.name)
        if len(raw_fields) != 1:
            raise EditRefused("The form contains ambiguous field names.")
        objects = [(field.obj, ("/V", "/I", "/TI")),
                   (pdf.Root.AcroForm, ("/NeedAppearances",))]
        raw = raw_fields[0]
        widgets = list(_field_widgets(raw.obj))
        objects += [(widget, ("/AP", "/AS")) for widget in widgets]
        needs_appearances = pdf.Root.AcroForm.get("/NeedAppearances")
        self.before = _snapshot(objects)
        try:
            if self.hit.kind == "checkbox":
                states = [str(name) for widget in widgets for name in widget.AP.N if name != "/Off"]
                if self.value and not states:
                    raise EditRefused("The checkbox has no on appearance.")
                selected = pikepdf.Name(states[0] if self.value else "/Off")
                raw.set_value(selected)
                for widget in widgets:
                    widget.AS = selected if str(selected) in widget.AP.N else pikepdf.Name.Off
            else:
                field.value = str(self.value)
                if self.hit.kind == "choice" and "/I" in field.obj:
                    # The prior selected index must not override the new value.
                    del field.obj["/I"]
                display = str(field.value or "")
                if self.hit.kind == "choice":
                    display = next((label for label, export in self.hit.choices if export == display), display)
                for widget in widgets:
                    widget.AP = _text_appearance(pdf, widget, display, self.hit, raw)
                if needs_appearances is None and pdf.Root.AcroForm.get("/NeedAppearances"):
                    del pdf.Root.AcroForm["/NeedAppearances"]
                elif needs_appearances is not None:
                    pdf.Root.AcroForm.NeedAppearances = needs_appearances
            self.after = _snapshot(objects)
        except Exception:
            _restore(self.before)
            raise

    def undo(self):
        _restore(self.before)

