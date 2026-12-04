"""EditSession: one per open document. Owns the edit layer (PDF-space objects) and the undo stack,
builds verified edit plans (heavy; safe to run on a worker thread) and commits them (GUI thread)."""
from __future__ import annotations
import io
from dataclasses import dataclass, field, replace
from typing import Callable
import pikepdf
import pypdfium2 as pdfium
from ..core.document import PdfDocument
from ..core.pdfium_lock import locked
from . import commands as C
from . import pdfium_edit as pe
from .fonts import FontCatalog, default_catalog, guess_family, metrics
from .geometry import Rect
from .layer import EditLayer
from .objects import EditObject, ImageBox, PageKey, TextBox
from .undo import Command, MacroCommand, UndoStack
from .writer import text_size_needed

EditRefused = pe.EditRefused


@dataclass(frozen=True)
class TextStyle:
    family: str = "Liberation Sans"
    size: float = 12.0
    bold: bool = False
    italic: bool = False
    color: tuple[float, float, float] = (0.0, 0.0, 0.0)
    align: str = "left"
    line_spacing: float = 1.2
    char_spacing: float = 0.0
    horizontal_scale: float = 100.0


def default_style(run: pe.TextRun) -> TextStyle:
    fam, bold, italic = guess_family(run.font_name.split("+", 1)[-1] if run.sources or run.embedded else run.font_name)
    leading = ((run.lines[0].baseline[1] - run.lines[1].baseline[1]) / run.font_size
               if run.lines else 1.2)
    return TextStyle(fam, round(run.font_size, 2), bold, italic, tuple(round(c, 3) for c in run.color),
                     line_spacing=round(leading, 2), char_spacing=round(run.char_spacing, 2),
                     horizontal_scale=round(run.horizontal_scale, 2))


@dataclass
class EditPlan:
    title: str
    mode: str                         # native | replace | delete-text | image-transform | image-delete | image-replace
    page_key: PageKey
    revision: int
    old_text: str = ""
    new_text: str = ""
    warnings: list[str] = field(default_factory=list)   # shown in the preview; the user must accept them
    notes: list[str] = field(default_factory=list)
    build: Callable[[], list[Command]] = lambda: []


@dataclass(frozen=True)
class ChangeEvent:
    structural: bool   # page tree / content changed: the viewer must rebuild its renderer
    how: str           # do | undo | redo
    text: str


class EditSession:
    def __init__(self, doc: PdfDocument, catalog: FontCatalog | None = None):
        self.doc = doc
        self.catalog = catalog or default_catalog()
        from .fonts import import_embedded_fonts
        import_embedded_fonts(self.catalog,doc.pdf)
        self.layer = EditLayer()
        for objects in doc.restored_edits.values():
            for obj in objects:
                self.layer.add(obj)
        # Older state stored page consent on a single block. Normalize it across that page
        # without treating permission migration as an image/text edit.
        for key in doc.page_keys():
            if self.page_raster_allowed(key):
                for obj in self.layer.on_page(key):
                    if isinstance(obj,TextBox) and obj.ocr_source is not None and not obj.ocr_allow_page_raster:
                        self.layer.replace(replace(obj,ocr_allow_page_raster=True))
        self.stack = UndoStack(self._on_change)
        self.listeners: list[Callable[[ChangeEvent], None]] = []
        self._unsaved_new = doc.path is None   # a never-saved document stays modified even at the clean index

    # ---------------------------------------------------------------- stack plumbing
    def _on_change(self, cmd: Command, how: str) -> None:
        self.doc.revision += 1
        self.doc.modified = self._unsaved_new or not self.stack.is_clean()
        ev = ChangeEvent(cmd.structural, how, cmd.text)
        for fn in list(self.listeners):
            fn(ev)

    def push(self, cmd: Command) -> None:
        self.stack.push(cmd)

    def undo(self) -> bool:
        return self.stack.undo()

    def redo(self) -> bool:
        return self.stack.redo()

    def mark_saved(self) -> None:
        self._unsaved_new = False
        self.stack.set_clean()
        self.doc.modified = False

    # ---------------------------------------------------------------- layer objects
    def add_object(self, obj: EditObject, text: str | None = None) -> None:
        if isinstance(obj,TextBox) and obj.ocr_source is not None and self.page_raster_allowed(obj.page_key):
            obj=replace(obj,ocr_allow_page_raster=True)
        self.push(C.AddObject(self, obj, text))

    def remove_object(self, oid: str) -> None:
        obj = self.layer.get(oid)
        if isinstance(obj, TextBox) and obj.ocr_source is not None:
            from dataclasses import replace
            self.update_object(replace(obj, text=""), "Erase OCR text")
            return
        self.push(C.RemoveObject(self, oid))

    def update_object(self, after: EditObject, text: str = "Edit object", merge: str | None = None) -> None:
        before = self.layer.get(after.id)
        if before is None or before == after:
            return
        if isinstance(after, TextBox) and after.ocr_source is not None:
            visual_fields=("text","family","size","bold","italic","color","align","line_spacing",
                           "opacity","rotation","x0","y0","x1","y1","char_spacing","horizontal_scale")
            if any(getattr(before,name)!=getattr(after,name) for name in visual_fields):
                after = replace(after, ocr_original=None)
        self.push(C.UpdateObject(self, before, after, text, merge))

    def page_raster_allowed(self,key) -> bool:
        return any(isinstance(obj,TextBox) and obj.ocr_source is not None and obj.ocr_allow_page_raster
                   for obj in self.layer.on_page(key))

    def set_page_raster_permission(self,key,allowed: bool) -> None:
        commands=[]
        for obj in self.layer.on_page(key):
            if isinstance(obj,TextBox) and obj.ocr_source is not None and obj.ocr_allow_page_raster!=allowed:
                commands.append(C.UpdateObject(self,obj,replace(obj,ocr_allow_page_raster=allowed),
                                               "Allow page rasterization" if allowed else "Disallow page rasterization"))
        if commands:
            self.push(MacroCommand("Allow page rasterization" if allowed else "Disallow page rasterization",commands))

    def split_ocr_block(self,oid,position):
        from .ocr_blocks import split_block
        before=self.layer.get(oid)
        children=split_block(before,position)
        index=self.layer.all().index(before)
        self.push(MacroCommand("Split OCR block",[C.RemoveObject(self,oid)]+[
            C.AddObject(self,obj,index=index+n) for n,obj in enumerate(children)]))
        return children

    def merge_ocr_blocks(self,first_id,second_id):
        from .ocr_blocks import merge_blocks
        first,second=self.layer.get(first_id),self.layer.get(second_id)
        merged=merge_blocks(first,second)
        a,b=sorted((first,second),key=lambda obj:obj.x0)
        for other in self.layer.on_page(first.page_key):
            if isinstance(other,TextBox) and other.id not in (first_id,second_id) and other.ocr_source is not None:
                if (a.x1<=other.x0 and other.x1<=b.x0 and
                        min(a.ocr_source[3],other.ocr_source[3])>max(a.ocr_source[1],other.ocr_source[1])):
                    raise ValueError("Choose adjacent OCR blocks; another block lies between these two.")
        index=min(self.layer.all().index(first),self.layer.all().index(second))
        self.push(MacroCommand("Merge OCR blocks",[C.RemoveObject(self,first_id),C.RemoveObject(self,second_id),
                                                  C.AddObject(self,merged,index=index)]))
        return merged

    def layer_by_page_index(self) -> dict[int, list[EditObject]]:
        out: dict[int, list[EditObject]] = {}
        for i, key in enumerate(self.doc.page_keys()):
            objs = self.layer.on_page(key)
            if objs:
                out[i] = objs
        return out

    # ---------------------------------------------------------------- page operations
    def rotate_page(self, index: int, degrees: int = 90) -> None:
        self.push(C.RotatePage(self, self.doc.page_key(index), degrees))

    def insert_blank_after(self, index: int) -> None:
        self.push(C.InsertBlankPage(self, index + 1, self.doc.page_size(index)))

    def delete_page(self, index: int) -> None:
        self.push(C.DeletePage(self, self.doc.page_key(index)))

    def reorder_pages(self, new_order: list[int]) -> None:
        self.push(C.ReorderPages(self, new_order))

    # ---------------------------------------------------------------- existing content: planning
    def _resolve(self, key: PageKey, expected_index: int | None = None) -> int:
        i = self.doc.index_of_key(key)
        if i is None or (expected_index is not None and i != expected_index):
            raise EditRefused("The page order changed since the selection was made. Select again.")
        return i

    @locked
    def inspect_page(self, index: int) -> pe.PageContent:
        """Fresh inspection from the current document state (workers / tests)."""
        pdoc = pdfium.PdfDocument(self.doc.snapshot_bytes())
        try:
            return pe.inspect_page(pdoc, index)
        finally:
            pdoc.close()

    @locked
    def plan_text_edit(self, key: PageKey, run: pe.TextRun, new_text: str,
                       style: TextStyle | None = None) -> EditPlan:
        """Plan changing an existing text run. Heavy: call from a worker. Nothing is modified."""
        i = self._resolve(key, run.page)
        rev = self.doc.revision
        data = self.doc.snapshot_bytes()
        pdoc = pdfium.PdfDocument(data)
        try:
            content = pe.inspect_page(pdoc, i)
        finally:
            pdoc.close()
        cur = next((r for r in (*content.runs, *content.blocks) if r == run), None)
        if cur is None:
            raise EditRefused("The text on the page changed since it was selected. Select it again.")
        if run.sources or (run.embedded and run.render_mode == 0 and not run.skewed and abs(run.rotation) < .1
                           and min(run.matrix_scale) > 0):
            return self._plan_grouped_text(key, i, rev, data, content, run, new_text, style)
        warnings = pe.describe_overlaps(pe.overlaps_for(content, run.index))
        base_style = default_style(run)
        style = style or base_style
        style_changed = style != base_style
        plan = EditPlan("Edit text", "replace", key, rev, run.text, new_text, warnings)

        if new_text == "":
            out = pe.remove_objects(data, i, [(run.index, "text", run.text)])
            plan.title, plan.mode = "Delete text", "delete-text"
            plan.notes.append("The text is removed from the page content stream.")
            plan.build = lambda: [C.ContentSwap(self, key, out, "Delete text")]
            return plan

        if not style_changed and "\n" not in new_text and run.native_ok:
            try:
                out = pe.native_set_text(data, i, run.index, run.text, new_text)
                plan.mode = "native"
                plan.notes.append(f"In-place edit: the text object is rewritten in its original font "
                                  f"({run.font_name}), size, colour and position.")
                self._width_warning(plan, run, new_text, style)
                plan.build = lambda: [C.ContentSwap(self, key, out, "Edit text")]
                return plan
            except EditRefused as e:
                plan.notes.append(f"In-place rewrite not possible ({e}). Using remove-and-replace.")
        elif not run.native_ok:
            plan.notes.append("The original font is embedded or non-standard, so its glyphs cannot be "
                              "reused for new text. Using remove-and-replace.")
        else:
            plan.notes.append("Font/size/colour/layout changed. Using remove-and-replace.")

        if run.skewed or abs(((run.rotation + 180) % 360) - 180) > 0.5:
            raise EditRefused("Rotated or skewed text can only be edited in place (standard fonts, unchanged "
                              "style). Remove-and-replace for rotated text is not supported.")
        spacing = style.char_spacing
        if not style_changed:
            # Compare the native line's actual appearance when original font reuse is unavailable.
            from .font_match import match_font
            pdoc = pdfium.PdfDocument(data)
            try:
                page = pdoc[i]
                try:
                    page.set_rotation(0)
                    bitmap = page.render(scale=3)
                    try: image = bitmap.to_pil().convert("RGB").copy()
                    finally: bitmap.close()
                    from .geometry import PageTransform
                    tr = PageTransform(tuple(page.get_bbox()),0,image.width,image.height)
                    x,y,w,h = tr.rect_to_px(run.bbox)
                    sample = image.crop((int(x),int(y),int(x+w+1),int(y+h+1)))
                    matched = match_font(sample,run.text,3,self.catalog)
                finally: page.close()
            finally: pdoc.close()
            requested = self.catalog.find(run.font_name,style.bold,style.italic)
            from .fonts import covers
            if requested is not None and not covers(requested,new_text):
                from dataclasses import replace
                style = replace(style,family=requested.family)
            elif matched:
                from dataclasses import replace
                style = replace(style,family=matched.family,bold=matched.bold,italic=matched.italic)
                spacing = style.char_spacing if run.spacing_known else matched.char_spacing
                plan.notes.append(f"Local visual font match: {matched.family}; approximate, not exact identification.")
        face, missing, note = self.catalog.resolve(style.family, style.bold, style.italic, new_text)
        if face is None:
            raise EditRefused("No usable font is installed for the replacement text.")
        if note:
            plan.warnings.append(note)
        if missing:
            plan.warnings.append("These characters have no glyph in the chosen font: " + " ".join(missing[:20]))
        out = pe.remove_objects(data, i, [(run.index, "text", run.text)])
        asc, _d = metrics(face)
        box = TextBox(key, 0, 0, 1, 1, new_text, face.family, style.size, style.bold, style.italic, style.color,
                      style.align, style.line_spacing, origin="replacement")
        w, h = text_size_needed(box, self.catalog)
        x0 = run.bbox[0] if style.align != "left" else run.baseline[0]
        y1 = run.baseline[1] + asc * style.size
        x1 = max(x0 + w + 1.0, run.bbox[2]) if style.align != "left" else x0 + w + 1.0
        box = TextBox(key, x0, y1 - h, x1, y1, new_text, face.family, style.size, style.bold, style.italic,
                      style.color, style.align, style.line_spacing, origin="replacement")
        from dataclasses import replace
        box = replace(box,char_spacing=spacing,horizontal_scale=style.horizontal_scale)
        self._width_warning(plan, run, new_text, style, w)
        if face.family == run.font_name:
            plan.notes.append("The original embedded TrueType program is reused after Unicode coverage and embedding-permission checks.")
        else:
            plan.warnings.append(f"The original font is not reused. Closest available font '{face.family}' substitutes '{run.font_name}'; glyph shapes and spacing may differ.")
        plan.notes.append("The old text object is removed from the page content (not covered); the "
                          "replacement is real text in an embedded font.")
        plan.build = lambda: [C.ContentSwap(self, key, out, "Edit text"), C.AddObject(self, box, "Edit text")]
        return plan

    def _plan_grouped_text(self, key, i, rev, data, content, run, new_text, style):
        from reportlab.pdfbase.pdfmetrics import stringWidth
        from .writer import append_replacement_text

        base = default_style(run)
        style = style or base
        old_lines = run.lines or (run,)
        values = new_text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if new_text else []
        keep = {n for n, (old, value) in enumerate(zip(old_lines, values)) if old.text == value}
        if style != base:
            keep.clear()
        targets = [target for n, line in enumerate(old_lines) if n not in keep for target in line.targets]
        plan = EditPlan("Edit text" if values else "Delete text", "replace" if values else "delete-text",
                        key, rev, run.text, new_text)
        if not targets and len(values) == len(old_lines):
            raise EditRefused("No changes.")
        out = pe.remove_text_sources(data, i, content, targets) if targets else data
        if values:
            pending = "\n".join(value for n, value in enumerate(values) if n not in keep)
            family = style.family
            embedded = self.catalog.find(run.font_name, style.bold, style.italic)
            from .fonts import covers
            if (style.family == base.family and self.catalog.find(family, style.bold, style.italic) is None
                    and embedded and not covers(embedded, pending)):
                family = embedded.family
            face, missing, note = self.catalog.resolve(family, style.bold, style.italic, pending)
            if face is None or missing:
                raise EditRefused("No available font covers the replacement text.")
            if note:
                plan.warnings.append(note)
            original_family = run.font_name.split("+", 1)[-1].lower()
            if (style == base and face.family != run.font_name
                    and not original_family.startswith(face.family.replace(" ", "").lower())):
                plan.warnings.append(f"Font '{face.family}' substitutes '{run.font_name}'.")
            # PDFium's matrix already includes Tz. Apply only the relative
            # change from the original setting when reconstructing the line.
            hscale = 100 * run.matrix_scale[0] / run.matrix_scale[1]
            if base.horizontal_scale > 0:
                hscale *= style.horizontal_scale / base.horizontal_scale
            draw_style = replace(style, size=run.font_size if style.size == base.size else style.size,
                                 color=run.color if style.color == base.color else style.color,
                                 char_spacing=style.char_spacing * run.matrix_scale[1],
                                 horizontal_scale=hscale)
            placements = []
            for n, value in enumerate(values):
                if n in keep or not value.strip():
                    continue
                anchor = old_lines[min(n, len(old_lines) - 1)]
                x, y = anchor.baseline
                if style.line_spacing != base.line_spacing:
                    y = run.baseline[1] - n * draw_style.size * style.line_spacing
                elif n >= len(old_lines):
                    y -= (n - len(old_lines) + 1) * draw_style.size * style.line_spacing
                width = (stringWidth(value, face.rl_name, draw_style.size)
                         + max(0, len(value) - 1) * draw_style.char_spacing) * hscale / 100
                if style.align == "center":
                    x = (anchor.bbox[0] + anchor.bbox[2] - width) / 2
                elif style.align == "right":
                    x = anchor.bbox[2] - width
                placements.append((value, x, y))
                if x + width > run.bbox[2] + 2:
                    plan.warnings.append("The replacement extends beyond the original text width.")
            if len(values) > len(old_lines):
                plan.warnings.append("Additional lines extend below the original block.")
            if placements:
                out = append_replacement_text(out, i, placements, face, draw_style, run.opacity)
                pe.verify_replacement_text(out, i, placements)
            plan.warnings = list(dict.fromkeys(plan.warnings))
        plan.build = lambda: [C.ContentSwap(self, key, out, plan.title)]
        return plan

    def _width_warning(self, plan: EditPlan, run: pe.TextRun, new_text: str, style: TextStyle,
                       width: float | None = None) -> None:
        if width is None:
            face = self.catalog.find(style.family, style.bold, style.italic)
            if face is None:
                return
            width, _h = text_size_needed(TextBox(plan.page_key, 0, 0, 1, 1, new_text, face.family, style.size,
                                                 style.bold, style.italic), self.catalog)
        old_w = run.bbox[2] - run.bbox[0]
        if width > old_w + 2.0:
            plan.warnings.append(f"The new text is about {width - old_w:.0f} pt wider than the original and may "
                                 "run into nearby content.")

    @locked
    def plan_image_edit(self, key: PageKey, index: int, info: pe.PageObjectInfo, rect: Rect,
                        rotation: float = 0.0) -> EditPlan:
        i = self._resolve(key, index)
        rev = self.doc.revision
        data = self.doc.snapshot_bytes()
        from .image_anchors import find_anchor
        content = self._content_of(data, i)
        if not 0 <= info.index < len(content.objects) or content.objects[info.index] != info:
            raise EditRefused("Select the image again. It has changed.")
        anchor = find_anchor(self.doc.pdf.pages[i], info, pe.image_fingerprint(data, i, info.index),
                             sum(obj.kind == "image" for obj in content.objects))
        if anchor is not None:
            from .flow_image import IMAGE_LAYOUTS, plan_image_layout
            if anchor.mode in dict(IMAGE_LAYOUTS):
                return plan_image_layout(self, i, key, info, anchor.mode,
                                         rect=rect, rotation=rotation, old_anchor=anchor)
        out = pe.set_image_rect(data, i, info.index, rect, rotation)
        plan = EditPlan("Transform image", "image-transform", key, rev)
        plan.notes.append("The existing image object's placement matrix is changed; image data is untouched.")
        plan.build = lambda: [C.ContentSwap(self, key, out, "Transform image")]
        return plan

    @locked
    def plan_image_delete(self, key: PageKey, index: int, info: pe.PageObjectInfo) -> EditPlan:
        i = self._resolve(key, index)
        rev = self.doc.revision
        data = self.doc.snapshot_bytes()
        content = self._content_of(data, i)
        warnings = pe.describe_overlaps(pe.overlaps_for(content, info.index))
        out = pe.remove_objects(data, i, [(info.index, "image", "")])
        plan = EditPlan("Delete image", "image-delete", key, rev, warnings=warnings)
        from .image_anchors import UpdateImageAnchor, find_anchor
        anchor = find_anchor(self.doc.pdf.pages[i], info, pe.image_fingerprint(data, i, info.index),
                             sum(obj.kind == "image" for obj in content.objects))
        commands = [C.ContentSwap(self, key, out, "Delete image")]
        if anchor is not None:
            commands.append(UpdateImageAnchor(self, key, anchor, None))
        plan.build = lambda: commands
        return plan

    @locked
    def plan_image_replace(self, key: PageKey, index: int, info: pe.PageObjectInfo, image_bytes: bytes) -> EditPlan:
        i = self._resolve(key, index)
        rev = self.doc.revision
        data = self.doc.snapshot_bytes()
        content = self._content_of(data, i)
        warnings = pe.describe_overlaps(pe.overlaps_for(content, info.index))
        out = pe.remove_objects(data, i, [(info.index, "image", "")])
        l, b, r, t = info.bbox
        box = ImageBox(key, l, b, r, t, image_bytes, lock_aspect=False)
        plan = EditPlan("Replace image", "image-replace", key, rev, warnings=warnings)
        plan.notes.append("The old image object is removed; the new image is placed over its bounds (stretched "
                          "to fit; resize afterwards to restore its aspect ratio).")
        plan.build = lambda: [C.ContentSwap(self, key, out, "Replace image"), C.AddObject(self, box, "Replace image")]
        return plan

    @staticmethod
    def _content_of(data: bytes, index: int) -> pe.PageContent:
        pdoc = pdfium.PdfDocument(data)
        try:
            return pe.inspect_page(pdoc, index)
        finally:
            pdoc.close()

    def commit(self, plan: EditPlan) -> None:
        if plan.revision != self.doc.revision:
            raise EditRefused("The document changed while the edit was being prepared. Try again.")
        cmds = plan.build()
        self.push(cmds[0] if len(cmds) == 1 else MacroCommand(plan.title, cmds))
