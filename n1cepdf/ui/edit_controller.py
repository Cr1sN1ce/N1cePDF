"""EditController: tool state machine for one document tab.

Mouse input is mapped viewport -> page pixels -> PDF space (PageTransform), so hit-testing and edits are
correct at any zoom, scroll position and page rotation. Added objects live in the EditLayer and every change
is an undoable command. Existing text/images are changed through verified PDFium edit plans that are
computed on a worker thread and shown to the user (with all warnings) before being applied.
"""
from __future__ import annotations
import logging
from dataclasses import dataclass, field, fields, replace
from PySide6.QtCore import QBuffer, QIODevice, QObject, QPointF, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu, QMessageBox
from ..edit import pdfium_edit as pe
from ..edit.geometry import Rect, point_in_rect
from ..edit.image_import import IMAGE_FILTER, MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, ImageImportError, read_image
from ..edit.objects import (Comment, EditObject, ImageBox, Ink, Markup, Shape, TextBox, bbox, moved, new_id,
                            with_rect)
from ..edit.preview import display_bounds
from ..edit.session import EditPlan, EditRefused
from ..edit.writer import fit_text_box
from .edit_overlay import EditOverlay
from .icons import make_icon
from .edit_tools import MARKUP_TOOLS, TOOL_BY_ID
from .properties_panel import PropertiesPanel, ToolOptions
from .text_dialog import EditPlanDialog

log = logging.getLogger(__name__)
PX_PER_PT = 96.0 / 72.0
_RESIZE_CURSORS = {"tl": "SizeFDiagCursor", "br": "SizeFDiagCursor", "tr": "SizeBDiagCursor",
                   "bl": "SizeBDiagCursor", "t": "SizeVerCursor", "b": "SizeVerCursor",
                   "l": "SizeHorCursor", "r": "SizeHorCursor"}


@dataclass
class ExistingSel:
    kind: str                       # text | image
    page: int
    key: tuple
    rect: Rect
    run: pe.TextRun | None = None
    info: pe.PageObjectInfo | None = None


@dataclass
class _Drag:
    kind: str                       # move | resize | ink | shape | existing-move | existing-resize
    page: int
    start: tuple[float, float]
    before: EditObject | None = None
    current: EditObject | None = None
    handle: str | None = None
    rect: Rect | None = None        # existing image rectangle (PDF space)
    new_rect: Rect | None = None
    points: list = field(default_factory=list)
    shape: str = "rect"
    moved: bool = False


def raw_rect(o: EditObject) -> Rect:
    return (min(o.x0, o.x1), min(o.y0, o.y1), max(o.x0, o.x1), max(o.y0, o.y1))


def object_bounds(obj: EditObject) -> Rect:
    """Selection follows the editable box; an OCR mask stays at its original location."""
    if isinstance(obj, TextBox) and obj.ocr_source is not None:
        return display_bounds(replace(obj, ocr_source=None), 0.0)
    return display_bounds(obj, 0.0) if isinstance(obj, (TextBox, ImageBox)) else bbox(obj)


class EditController(QObject):
    selection_changed = Signal(object)
    tool_changed = Signal(str)
    status = Signal(str)

    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.view = tab.view
        self.session = tab.session
        self.overlay = EditOverlay(tab)
        self.panel: PropertiesPanel | None = None
        self.tool = "browse"
        self.options = ToolOptions()
        fams = self.session.catalog.families()
        self.options.families = fams
        for pref in ("Liberation Sans", "Arial", "DejaVu Sans", "Noto Sans"):
            if pref in fams:
                self.options.text_family = pref
                break
        else:
            if fams:
                self.options.text_family = fams[0]
        self.selected_id: str | None = None
        self.existing: ExistingSel | None = None
        self._drag: _Drag | None = None
        self._planning = False
        self.flow = None
        self.field_editor = None
        self._preparing_flow = False
        self._clip: EditObject | None = None
        self._runs: dict[tuple, pe.PageContent] = {}
        self.view.tool_handler = self
        self.view.selection_finished.connect(self._finish_markup)
        self.view.rebuilt.connect(self._on_view_rebuilt)
        self.session.listeners.append(self.on_session_event)
        self.overlay.rebuild()

    # ------------------------------------------------------------------ wiring
    def attach_panel(self, panel: PropertiesPanel) -> None:
        self.panel = panel
        panel.set_families(self.options.families)
        panel.object_changed.connect(self.on_object_changed)
        panel.option_changed.connect(self.on_option_changed)
        panel.action_requested.connect(self.on_action)
        panel.show_tool_options(self.tool, self.options)

    def _say(self, text: str) -> None:
        self.status.emit(text)

    # ------------------------------------------------------------------ tools
    def set_tool(self, tool_id: str) -> None:
        if self.field_editor is not None and not self.field_editor.finish():
            self.tool_changed.emit(self.tool)
            return
        if tool_id not in TOOL_BY_ID:
            raise ValueError(f"unknown tool {tool_id}")
        if self.flow is not None and tool_id != self.tool:
            if tool_id == "add_image":
                self.tool_changed.emit(self.tool)
                self.flow.apply(lambda: self.set_tool(tool_id))
                return
            self._say("Apply or cancel the active paragraph before changing tools.")
            self.tool_changed.emit(self.tool)
            return
        self._abort_drag()
        if tool_id != self.tool:
            self.deselect()
            self.view.clear_selection()
        self.tool = tool_id
        if tool_id == "flow_text":
            self.tab.prepare_document_text()
        t = TOOL_BY_ID[tool_id]
        if tool_id == "browse" or tool_id in MARKUP_TOOLS:
            self.view.viewport().unsetCursor()
        else:
            self.view.viewport().setCursor(getattr(Qt.CursorShape, t.cursor))
        if self.panel is not None and self.selected_id is None and self.existing is None:
            self.panel.show_tool_options(tool_id, self.options)
        self._say(t.hint)
        self.tool_changed.emit(tool_id)

    def cancel(self) -> bool:
        """Esc: abort the inline draft, drag or selection."""
        if self.field_editor is not None:
            self.field_editor.close()
            return True
        if self.flow is not None:
            self.cancel_flow()
            return True
        if self._drag is not None:
            self._abort_drag()
            return True
        if self.selected_id is not None or self.existing is not None:
            self.deselect()
            return True
        if self.view.has_selection:
            self.view.clear_selection()
            return True
        if self.tool != "browse":
            self.set_tool("browse")
            return True
        return False

    def _abort_drag(self) -> None:
        d, self._drag = self._drag, None
        self.overlay.clear_temp()
        if d is not None and d.before is not None:
            self.overlay.revert_temp(d.before)
            self._refresh_selection_visual()
        if d is not None and d.kind.startswith("existing"):
            self._refresh_selection_visual()

    # ------------------------------------------------------------------ geometry helpers
    @property
    def _ppp(self) -> float:
        return self.view.zoom * PX_PER_PT

    def _tr(self, page: int):
        return self.overlay.transform(page)

    def _local(self, page: int, view_pos) -> tuple[float, float]:
        sp = self.view.mapToScene(view_pos)
        o = self.view.page_item(page).pos()
        w, h = self.view.page_px_size(page)
        return min(max(sp.x() - o.x(), 0.0), w), min(max(sp.y() - o.y(), 0.0), h)

    def _hit_layer(self, key, px: float, py: float, kinds: tuple | None = None) -> EditObject | None:
        pad = 4.0 / self._ppp
        for o in reversed(self.session.layer.on_page(key)):
            if kinds and not isinstance(o, kinds):
                continue
            r = object_bounds(o)
            if point_in_rect(px, py, r, pad):
                return o
        return None

    # ------------------------------------------------------------------ selection
    def deselect(self) -> None:
        self.selected_id = None
        self.existing = None
        self.session.stack.break_merge()
        self.overlay.clear_selection()
        if self.panel is not None:
            self.panel.show_tool_options(self.tool, self.options)
        self.selection_changed.emit(None)

    def select(self, obj: EditObject) -> None:
        # Objects are immutable snapshots; permission changes may have replaced the value.
        # Always display the current layer state rather than stale checkbox/text properties.
        obj = self.session.layer.get(obj.id)
        if obj is None:
            self.deselect()
            return
        self.existing = None
        self.selected_id = obj.id
        self.session.stack.break_merge()
        self._refresh_selection_visual()
        if self.panel is not None:
            self.panel.show_object(obj)
        self.selection_changed.emit(obj)

    def selected_object(self) -> EditObject | None:
        return self.session.layer.get(self.selected_id) if self.selected_id else None

    def _refresh_selection_visual(self) -> None:
        o = self.selected_object()
        if o is not None:
            page = self.tab.doc.index_of_key(o.page_key)
            if page is None or page >= self.view.page_count:
                self.overlay.clear_selection()
                return
            box_like = isinstance(o, (TextBox, ImageBox, Shape))
            rot = getattr(o, "rotation", 0.0)
            rect = object_bounds(o)
            self.overlay.set_selection(page, rect, resizable=box_like and not rot)
        elif self.existing is not None:
            ex = self.existing
            self.overlay.set_selection(ex.page, ex.rect, resizable=ex.kind == "image", dashed=True)
        else:
            self.overlay.clear_selection()

    # ------------------------------------------------------------------ session events
    def on_session_event(self, ev) -> None:
        if self.field_editor is not None:
            self.field_editor.close()
        if self.flow is not None:
            self.cancel_flow()
        if not ev.structural:
            self.overlay.sync()
        # structural: the view reloads asynchronously and emits `rebuilt`, which rebuilds the overlay
        if ev.structural:
            self._runs.clear()
            self._abort_drag()
            if self.existing is not None:
                self.existing = None
                self.overlay.clear_selection()
                if self.panel is not None:
                    self.panel.show_tool_options(self.tool, self.options)
        if self.selected_id is not None:
            o = self.selected_object()
            if o is None or self.tab.doc.index_of_key(o.page_key) is None:
                self.deselect()
            else:
                self._refresh_selection_visual()
                if self.panel is not None and self._drag is None:
                    self.panel.show_object(o)

    def _on_view_rebuilt(self) -> None:
        self._runs.clear()
        self._refresh_selection_visual()

    # ------------------------------------------------------------------ mouse (called by DocumentView)
    def mouse_press(self, e) -> bool:
        if self.field_editor is not None:
            self.field_editor.finish()
            return True
        if self.tool in MARKUP_TOOLS:
            return False
        if self.flow is not None:
            self._say("Apply this paragraph with Ctrl+Enter or cancel it with Esc.")
            return True
        if self.tab.reloading:          # the view is being rebuilt after a structural edit: ignore input
            return True
        page, x, y, inside = self.view.locate(e.position().toPoint())
        if not inside:
            if self.tool == "browse":
                return False
            if self.tool in ("select", "edit_images", "flow_text"):
                self.deselect()
            return True
        tr = self._tr(page)
        px, py = tr.to_pdf(x, y)
        if self.tool in ("browse", "flow_text") and self._press_form_field(page, px, py):
            return True
        if self.tool == "browse":
            return False
        getattr(self, "_press_" + self.tool)(page, x, y, tr, px, py, e)
        return True

    def mouse_move(self, e) -> bool:
        if self.tool == "browse" or self.tool in MARKUP_TOOLS:
            return False
        d = self._drag
        if d is not None:
            x, y = self._local(d.page, e.position().toPoint())
            self._drag_update(d, x, y, e)
            return True
        page, x, y, inside = self.view.locate(e.position().toPoint())
        self._hover(page, x, y, inside)
        return True

    def mouse_release(self, e) -> bool:
        if self.tool == "browse" or self.tool in MARKUP_TOOLS or self._drag is None:
            return False
        d, self._drag = self._drag, None
        self.overlay.clear_temp()
        self._drag_finish(d)
        return True

    def double_click(self, e) -> bool:
        if self.tool in ("select", "flow_text"):
            o = self.selected_object()
            if isinstance(o, TextBox) and self.panel is not None:
                self.panel.focus_text_editor()
                return True
        return False

    def key_press(self, e) -> bool:
        o = self.selected_object()
        if o is None or self.tool != "select":
            return False
        step = (10.0 if e.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1.0)
        d = {int(Qt.Key.Key_Left): (-step, 0.0), int(Qt.Key.Key_Right): (step, 0.0),
             int(Qt.Key.Key_Up): (0.0, step), int(Qt.Key.Key_Down): (0.0, -step)}.get(int(e.key()))
        if d is None:
            return False
        self.session.update_object(moved(o, *d), f"Move {o.kind}", merge="nudge")
        return True

    def _hover(self, page: int, x: float, y: float, inside: bool) -> None:
        cursor = getattr(Qt.CursorShape, TOOL_BY_ID[self.tool].cursor)
        sel = self.selected_object()
        rect, resizable, sel_page = None, False, None
        if sel is not None:
            sel_page = self.tab.doc.index_of_key(sel.page_key)
            rect = object_bounds(sel)
            resizable = isinstance(sel, (TextBox, ImageBox, Shape)) and not getattr(sel, "rotation", 0.0)
        elif self.existing is not None:
            sel_page, rect, resizable = self.existing.page, self.existing.rect, self.existing.kind == "image"
        if rect is not None and sel_page == page and inside:
            h = self.overlay.handle_at(page, rect, x, y) if resizable else None
            if h:
                cursor = getattr(Qt.CursorShape, _RESIZE_CURSORS[h])
            else:
                px, py = self._tr(page).to_pdf(x, y)
                if point_in_rect(px, py, rect, 0):
                    cursor = Qt.CursorShape.SizeAllCursor
        self.view.viewport().setCursor(cursor)

    # ------------------------------------------------------------------ tool: select / move
    def _press_select(self, page, x, y, tr, px, py, e) -> None:
        sel = self.selected_object()
        if sel is not None and self.tab.doc.index_of_key(sel.page_key) == page:
            rect = object_bounds(sel)
            resizable = isinstance(sel, (TextBox, ImageBox, Shape)) and not getattr(sel, "rotation", 0.0)
            h = self.overlay.handle_at(page, rect, x, y) if resizable else None
            if h:
                self._drag = _Drag("resize", page, (x, y), sel, sel, handle=h)
                return
        hit = self._hit_layer(self.tab.doc.page_key(page), px, py)
        if hit is None:
            self.deselect()
            return
        if hit.id != self.selected_id:
            self.select(hit)
        self._drag = _Drag("move", page, (x, y), hit, hit)

    def _drag_update(self, d: _Drag, x: float, y: float, e) -> None:
        tr = self._tr(d.page)
        shift = bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if abs(x - d.start[0]) + abs(y - d.start[1]) > 2.0:
            d.moved = True
        if d.kind == "move":
            dx, dy = tr.delta_to_pdf(x - d.start[0], y - d.start[1])
            d.current = moved(d.before, dx, dy)
            self.overlay.show_temp(d.current)
            self._refresh_selection_visual_for(d.current)
        elif d.kind == "resize":
            d.current = self._resized(d.before, d.handle, x, y, tr, shift)
            self.overlay.show_temp(d.current)
            self._refresh_selection_visual_for(d.current)
        elif d.kind == "ink":
            p = tr.to_pdf(x, y)
            if not d.points or abs(p[0] - d.points[-1][0]) + abs(p[1] - d.points[-1][1]) > 0.5 / self._ppp:
                d.points.append(p)
            self.overlay.temp_ink(d.page, d.points, self.options.ink_color, self.options.ink_width)
        elif d.kind == "shape":
            a, b = tr.to_pdf(*d.start), tr.to_pdf(x, y)
            d.points = [a, b]
            self.overlay.temp_shape(d.page, self._make_shape(d.page, d.shape, a, b))
        elif d.kind == "existing-move":
            dx, dy = tr.delta_to_pdf(x - d.start[0], y - d.start[1])
            r = d.rect
            d.new_rect = (r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy)
            self.overlay.set_selection(d.page, d.new_rect, resizable=True, dashed=True)
        elif d.kind == "existing-resize":
            probe = ImageBox(self.tab.doc.page_key(d.page), *d.rect, lock_aspect=True)
            d.new_rect = raw_rect(self._resized(probe, d.handle, x, y, tr, shift))
            self.overlay.set_selection(d.page, d.new_rect, resizable=True, dashed=True)

    def _refresh_selection_visual_for(self, o: EditObject) -> None:
        page = self.tab.doc.index_of_key(o.page_key)
        if page is not None:
            rect = object_bounds(o)
            self.overlay.set_selection(page, rect, resizable=isinstance(o, (TextBox, ImageBox, Shape))
                                       and not getattr(o, "rotation", 0.0))

    def _resized(self, o: EditObject, handle: str, x: float, y: float, tr, shift: bool) -> EditObject:
        rx, ry, rw, rh = tr.rect_to_px(raw_rect(o))
        left, top, right, bottom = rx, ry, rx + rw, ry + rh
        if "l" in handle:
            left = min(x, right - 6.0)
        if "r" in handle:
            right = max(x, left + 6.0)
        if "t" in handle:
            top = min(y, bottom - 6.0)
        if "b" in handle:
            bottom = max(y, top + 6.0)
        keep = isinstance(o, ImageBox) and (o.lock_aspect or shift) or (shift and isinstance(o, Shape))
        if keep and rw > 0 and rh > 0:
            ratio = rw / rh
            w, h = right - left, bottom - top
            if handle in ("l", "r"):
                h = w / ratio
                cy = (ry + ry + rh) / 2
                top, bottom = cy - h / 2, cy + h / 2
            elif handle in ("t", "b"):
                w = h * ratio
                cx = rx + rw / 2
                left, right = cx - w / 2, cx + w / 2
            else:  # corner: width drives, the opposite corner stays anchored
                h = w / ratio
                if "t" in handle:
                    top = bottom - h
                else:
                    bottom = top + h
        rect = tr.rect_to_pdf(left, top, right - left, bottom - top)
        return with_rect(o, rect)

    def _drag_finish(self, d: _Drag) -> None:
        if d.kind in ("move", "resize"):
            after = d.current
            if d.moved and after is not None and after != d.before:
                self.session.update_object(after, f"{'Move' if d.kind == 'move' else 'Resize'} {after.kind}")
            else:
                self.overlay.revert_temp(d.before)
                self._refresh_selection_visual()
        elif d.kind == "ink":
            if len(d.points) >= 2:
                o = self.options
                self.session.add_object(Ink(self.tab.doc.page_key(d.page), (tuple(d.points),), o.ink_color,
                                            o.ink_width, 1.0), "Draw")
        elif d.kind == "shape":
            if d.moved and len(d.points) == 2:
                shape = self._make_shape(d.page, d.shape, d.points[0], d.points[1])
                self.session.add_object(shape, "Add shape")
                self.select(shape)
        elif d.kind.startswith("existing") and d.moved and d.new_rect and self.existing is not None:
            ex = self.existing
            self._run_plan(lambda: self.session.plan_image_edit(ex.key, ex.page, ex.info, d.new_rect))

    # ------------------------------------------------------------------ tool: add text
    def _press_add_text(self, page, x, y, tr, px, py, e) -> None:
        o = self.options
        key = self.tab.doc.page_key(page)
        h = o.text_size * 1.2 + o.text_size * 0.25
        box = TextBox(key, px, py - h, px + 180.0, py, "Text", o.text_family, o.text_size, o.text_bold,
                      o.text_italic, o.text_color)
        box = fit_text_box(box, self.session.catalog)
        self.session.add_object(box, "Add text")
        self.select(box)
        if self.panel is not None:
            self.panel.focus_text_editor()

    # ------------------------------------------------------------------ tool: shapes / draw
    def _make_shape(self, page: int, kind: str, a, b) -> Shape:
        o = self.options
        return Shape(self.tab.doc.page_key(page), kind, a[0], a[1], b[0], b[1], o.stroke,
                     o.fill if kind in ("rect", "ellipse") else None, o.width, o.opacity)

    def _press_shapes(self, page, x, y, tr, px, py, e) -> None:
        self._drag = _Drag("shape", page, (x, y), shape=self.options.shape)

    def _press_draw(self, page, x, y, tr, px, py, e) -> None:
        self._drag = _Drag("ink", page, (x, y), points=[(px, py)])

    # ------------------------------------------------------------------ tool: comment
    def _ask_comment_text(self) -> str | None:
        text, ok = QInputDialog.getMultiLineText(self.tab, "New comment", "Comment:")
        return text if ok and text.strip() else None

    def _press_comment(self, page, x, y, tr, px, py, e) -> None:
        text = self._ask_comment_text()
        if text is None:
            return
        c = Comment(self.tab.doc.page_key(page), px, py, text, self.options.author)
        self.session.add_object(c, "Add comment")
        self.select(c)

    # ------------------------------------------------------------------ tool: add image
    def _ask_image_path(self) -> str | None:
        path, _ = QFileDialog.getOpenFileName(self.tab, "Choose image", "",
                                              IMAGE_FILTER)
        return path or None

    def _load_image(self, path: str) -> tuple[bytes, int, int] | None:
        try:
            return read_image(path)
        except (OSError, ImageImportError) as ex:
            self._inform("Cannot read image", str(ex))
            return None

    def _press_add_image(self, page, x, y, tr, px, py, e) -> None:
        self.insert_image_at(page, px, py)

    def insert_image_at(self, page, px, py, path=None):
        path = path or self._ask_image_path()
        if not path:
            return
        loaded = self._load_image(path)
        if loaded is None:
            return
        self._queue_image(self.tab.doc.page_key(page), px, py, loaded)

    def _queue_image(self, key, px, py, loaded):
        def place():
            page = self.tab.doc.index_of_key(key)
            if page is None:
                self._say("The insertion page is no longer available.")
                return
            self._place_image(page, px, py, *loaded)
        self._apply_flow_then(place)

    def _place_image(self, page: int, px: float, py: float, data: bytes, wpx: int, hpx: int) -> None:
        left, bottom, right, top = self.tab.doc.page_crop_box(page)
        scale = min(.75, .6 * (right - left) / wpx, .9 * (top - bottom) / hpx)
        w, h = wpx * scale, hpx * scale
        px = max(left, min(px, right - w))
        py = min(top, max(py, bottom + h))
        box = ImageBox(self.tab.doc.page_key(page), px, py - h, px + w, py, data)
        self.session.add_object(box, "Add image")
        self.select(box)

    # ------------------------------------------------------------------ existing content (async)
    def _with_page_content(self, page: int, cb, on_error=None) -> None:
        r = self.tab.renderer
        key = (id(r), page)
        if key in self._runs:
            cb(self._runs[key])
            return

        def done(content) -> None:
            if r is not self.tab.renderer:
                if on_error is not None:
                    on_error(EditRefused("The page changed. Select the paragraph again."))
                return
            self._runs[key] = content
            cb(content)

        self.tab.submit(lambda cancel: r.page_content(page), done,
                        on_error or (lambda err: self._say(f"Could not read the page content ({type(err).__name__}).")))

    def cancel_flow(self) -> None:
        flow, self.flow = self.flow, None
        if flow is not None:
            flow.close()
            self.tab.state_changed.emit()

    def _press_form_field(self, page, px, py) -> bool:
        from ..edit.form_fill import field_at
        from .field_editor import FieldEditor

        if self.tab.busy:
            return False
        try:
            with self.tab.doc_lock:
                hit = field_at(self.tab.doc.pdf, page, px, py)
        except (EditRefused, ValueError, RuntimeError) as error:
            self._say(str(error))
            return True
        if hit is None:
            return False
        if hit.kind == "checkbox":
            self.fill_field(hit, not hit.value)
        else:
            self.field_editor = FieldEditor(self, page, hit)
            self.tab.state_changed.emit()
            key = "Ctrl+Enter" if hit.multiline else "Enter"
            self._say(f"Fill the field on the page. {key} applies the value; Esc cancels.")
        return True

    def fill_field(self, hit, value, on_success=None) -> bool:
        from ..edit.form_fill import FillField

        if self.tab.busy or self.tab.reloading:
            self._say("Please wait for the current operation to finish.")
            return False
        try:
            with self.tab.doc_lock:
                self.session.push(FillField(self.tab.doc, hit, value))
        except (EditRefused, ValueError, RuntimeError, OSError) as error:
            self._say(f"Could not fill the form field: {error}")
            return False
        if on_success:
            on_success()
        return True

    def _press_flow_text(self, page, x, y, tr, px, py, e) -> None:
        self._open_flow(page, px, py, bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier))

    def _apply_flow_then(self, callback) -> None:
        if self.flow is None:
            callback()
            return

        def after_apply():
            if not self.tab.reloading:
                callback()
                return

            def resume():
                if not self.tab.reloading:
                    self.tab.state_changed.disconnect(resume)
                    callback()

            self.tab.state_changed.connect(resume)

        self.flow.apply(after_apply)

    def open_document_block(self, page: int, block: pe.TextRun | TextBox) -> None:
        if self.flow is not None:
            key = self.tab.doc.page_key(page)

            def resume():
                index = self.tab.doc.index_of_key(key)
                if index is None:
                    return
                if isinstance(block, TextBox):
                    current = self.session.layer.get(block.id)
                    if current is not None:
                        self.open_document_block(index, current)
                    return

                def pick(content):
                    matches = [candidate for candidate in content.blocks if candidate.text == block.text]
                    if len(matches) == 1:
                        self.open_document_block(index, matches[0])
                    elif block in matches:
                        self.open_document_block(index, block)
                    else:
                        self._say("Select the block again from the refreshed document text.")

                self._with_page_content(index, pick)

            self._apply_flow_then(resume)
            return
        self.set_tool("flow_text")
        if self.tool != "flow_text":
            return
        self.view.go_to_page(page)
        left, bottom, right, top = bbox(block) if isinstance(block, TextBox) else block.bbox
        x, y = (left + right) / 2, (bottom + top) / 2
        self.view.centerOn(self.view.page_item(page).mapToScene(QPointF(*self._tr(page).to_px(x, y))))
        if isinstance(block, TextBox):
            self.select(block)
            self.panel.show()
            self.panel.focus_text_editor()
        else:
            self._open_flow(page, *block.baseline, preferred_run=block)

    def edit_form_region(self, page, region):
        if self.flow is not None:
            self._say("Finish the active text edit before editing a form occurrence.")
            return
        from ..edit.commands import ContentSwap
        from ..edit.nested_text import replace_form_text
        self.view.go_to_page(page)
        value, accepted = QInputDialog.getText(self.tab, "Edit form text occurrence", "Replacement text:",
                                              text=region.text)
        if not accepted or value == region.text:
            return
        key, revision = self.tab.doc.page_key(page), self.tab.doc.revision

        def plan():
            if self.tab.doc.revision != revision:
                raise EditRefused("Select the form text again. The document changed.")
            result = replace_form_text(self.tab.doc.snapshot_bytes(), page, region, value)
            title = "Edit form text occurrence"
            return EditPlan(title, "native", key, revision,
                            build=lambda: [ContentSwap(self.session, key, result, title)])

        self._run_plan(plan)

    def _open_flow(self, page, px, py, line_only=False, preferred_run=None) -> None:
        if self._preparing_flow or self._planning or self.tab.busy or self.tab.reloading:
            return
        key = self.tab.doc.page_key(page)
        hit = self._hit_layer(key, px, py, (TextBox,)) if preferred_run is None else None
        if hit is not None:
            self.select(hit)
            if self.panel is not None:
                self.panel.focus_text_editor()
            return
        pending = tuple(self.session.layer.on_page(key))
        if any(not isinstance(obj, (Comment, ImageBox, Ink, Markup)) for obj in pending):
            self._say("Save pending text and shapes before reflowing this page.")
            return
        revision = self.tab.doc.revision
        self._preparing_flow = True

        def fail(error):
            self._preparing_flow = False
            self._say(str(error) if isinstance(error, EditRefused) else "Could not prepare this paragraph.")

        def pick(content):
            if self.tool != "flow_text" or revision != self.tab.doc.revision:
                self._preparing_flow = False
                return
            lines = [r for r in content.runs if point_in_rect(px, py, r.bbox, 3.0)]
            if not lines and preferred_run is None:
                fail(EditRefused("Click an editable paragraph to start reflow."))
                return
            run = preferred_run
            if run is None:
                line = min(lines, key=lambda r: abs(py - (r.bbox[1] + r.bbox[3]) / 2))
                run = line if line_only else next((block for block in content.blocks if line in block.lines), line)

            def work(_cancel):
                from ..edit.flow_text import prepare_flow
                with self.tab.doc_lock:
                    doc = self.tab.doc
                    if revision != doc.revision:
                        raise EditRefused("The page changed. Select the paragraph again.")
                    data, crop, rotation = doc.snapshot_bytes(), doc.page_crop_box(page), doc.page_rotation(page)
                    protected = frozenset(i - page for i, page_key in enumerate(doc.page_keys())
                                          if i > page and self.session.layer.on_page(page_key))
                return prepare_flow(data, run, crop, rotation, pending, protected_successors=protected)

            def ready(draft):
                self._preparing_flow = False
                if self.tool == "flow_text" and revision == self.tab.doc.revision and not self.tab.reloading:
                    from .inline_flow import InlineFlow
                    self.flow = InlineFlow(self, draft, revision, (px, py))
                    self.tab.state_changed.emit()

            self.tab.submit(work, ready, fail)

        self._with_page_content(page, pick, on_error=fail)

    def _press_edit_images(self, page, x, y, tr, px, py, e) -> None:
        sel = self.selected_object()
        if isinstance(sel, ImageBox) or self._hit_layer(self.tab.doc.page_key(page), px, py, (ImageBox,)):
            self._press_select(page, x, y, tr, px, py, e)
            return
        ex = self.existing
        if ex is not None and ex.kind == "image" and ex.page == page:
            h = self.overlay.handle_at(page, ex.rect, x, y)
            if h:
                self._drag = _Drag("existing-resize", page, (x, y), handle=h, rect=ex.rect)
                return
            if point_in_rect(px, py, ex.rect, 0):
                self._drag = _Drag("existing-move", page, (x, y), rect=ex.rect)
                return
        self._with_page_content(page, lambda c: self._pick_image(page, c, px, py))

    def image_context_menu(self, point, global_point) -> bool:
        if self.tab.reloading or self._planning:
            return False
        page, x, y, inside = self.view.locate(point)
        if not inside:
            return False
        px, py = self._tr(page).to_pdf(x, y)
        key = self.tab.doc.page_key(page)
        overlay = self._hit_layer(key, px, py, (ImageBox,))
        revision = self.tab.doc.revision

        def show_page_menu(content):
            if self.tab.doc.revision != revision:
                return
            clipboard = QGuiApplication.clipboard()
            paste_image = clipboard.mimeData() is not None and clipboard.mimeData().hasImage()
            runs = [run for run in content.runs if point_in_rect(px, py, run.bbox, 2)]
            if not paste_image and not runs:
                return
            menu = QMenu(self.view)
            if runs:
                run = min(runs, key=lambda row: abs(py - row.baseline[1]))
                menu.addAction("Edit line in original position…", lambda: self.edit_fixed_line(key, run))
            if paste_image:
                menu.addAction("Paste image here", lambda: self.paste_image(key, px, py))
            menu.aboutToHide.connect(menu.deleteLater)
            menu.popup(global_point)

        def show(image):
            if self.tab.doc.revision != revision or self.tab.reloading:
                return
            from ..edit.flow_image import IMAGE_LAYOUTS
            menu = QMenu(self.view)
            move = menu.addAction("Move or resize")

            def with_current_image(action):
                def resolve():
                    if isinstance(image, ImageBox):
                        current = self.session.layer.get(image.id)
                        if current is not None:
                            index = self.tab.doc.index_of_key(current.page_key)
                            if index is not None:
                                action(index, current.page_key, current)
                                return
                    else:
                        index = self.tab.doc.index_of_key(key)
                        if index is not None:
                            def find(content):
                                matches = [obj for obj in content.objects
                                           if obj.kind == "image" and obj.bbox == image.bbox]
                                if len(matches) == 1:
                                    action(index, key, matches[0])
                                elif image in matches:
                                    action(index, key, image)
                                else:
                                    self._say("The image moved. Right-click it again at its new position.")
                            self._with_page_content(index, find)
                            return
                    self._say("Select the image again.")

                self._apply_flow_then(resolve)

            def select_image(index, _key, current):
                self.set_tool("edit_images")
                if isinstance(current, ImageBox):
                    self.select(current)
                else:
                    self._select_existing_image(index, current)

            move.triggered.connect(lambda: with_current_image(select_image))
            menu.addSeparator()
            for mode, label in IMAGE_LAYOUTS:
                action = menu.addAction(make_icon("wrap_" + mode, menu.palette().windowText().color().name()), label)
                action.triggered.connect(lambda _checked=False, mode=mode: with_current_image(
                    lambda index, page_key, current: self.apply_image_layout(index, page_key, current, mode)))
            menu.aboutToHide.connect(menu.deleteLater)
            menu.popup(global_point)

        if overlay is not None:
            show(overlay)
        else:
            def pick(content):
                image = next((obj for obj in reversed(content.objects)
                              if obj.kind == "image" and point_in_rect(px, py, obj.bbox, 1)), None)
                if image is not None:
                    show(image)
                else:
                    show_page_menu(content)
            self._with_page_content(page, pick)
        return True

    def edit_fixed_line(self, key, run):
        if self.flow is not None:
            self._say("Finish the active text edit before editing this line.")
            return
        value, accepted = QInputDialog.getText(self.tab, "Edit line in original position",
                                              "Replacement text:", text=run.text.strip())
        if accepted and value != run.text.strip():
            self._run_plan(lambda: self.session.plan_text_edit(key, run, value))

    def apply_image_layout(self, page, key, image, mode):
        from ..edit.flow_image import plan_image_layout
        self._run_plan(lambda: plan_image_layout(self.session, page, key, image, mode))

    def selected_image(self):
        obj = self.selected_object()
        if isinstance(obj, ImageBox):
            page = self.tab.doc.index_of_key(obj.page_key)
            return (page, obj.page_key, obj) if page is not None else None
        if self.existing is not None and self.existing.kind == "image":
            return self.existing.page, self.existing.key, self.existing.info
        return None

    def _pick_image(self, page: int, content: pe.PageContent, px: float, py: float) -> None:
        cands = [o for o in content.objects if o.kind == "image" and point_in_rect(px, py, o.bbox, 1.0)]
        if not cands:
            self.deselect()
            self._say("No editable image here.")
            return
        info = min(cands, key=lambda o: (o.bbox[2] - o.bbox[0]) * (o.bbox[3] - o.bbox[1]))
        self._select_existing_image(page, info)

    def _select_existing_image(self, page: int, info: pe.PageObjectInfo) -> None:
        self.selected_id = None
        self.existing = ExistingSel("image", page, self.tab.doc.page_key(page), info.bbox, info=info)
        self.overlay.set_selection(page, info.bbox, resizable=True, dashed=True)
        if self.panel is not None:
            self.panel.show_existing_image(info.bbox)
        self.selection_changed.emit(self.existing)

    # ------------------------------------------------------------------ tool: erase
    def _press_erase(self, page, x, y, tr, px, py, e) -> None:
        hit = self._hit_layer(self.tab.doc.page_key(page), px, py)
        if hit is not None:
            self.session.remove_object(hit.id)
            return
        self._with_page_content(page, lambda c: self._erase_existing(page, c, px, py))

    def _erase_existing(self, page: int, content: pe.PageContent, px: float, py: float) -> None:
        key = self.tab.doc.page_key(page)
        runs = [r for r in content.runs if point_in_rect(px, py, r.bbox, 2.0)]
        imgs = [o for o in content.objects if o.kind == "image" and point_in_rect(px, py, o.bbox, 1.0)]
        if runs:
            run = min(runs, key=lambda r: (r.bbox[2] - r.bbox[0]) * (r.bbox[3] - r.bbox[1]))
            self._run_plan(lambda: self.session.plan_text_edit(key, run, ""))
        elif imgs:
            info = imgs[0]
            self._run_plan(lambda: self.session.plan_image_delete(key, page, info))
        else:
            self._say("Only added objects, existing images and existing text lines can be erased.")

    # ------------------------------------------------------------------ plans (worker -> confirm -> commit)
    def _run_plan(self, build) -> None:
        if self._planning or self.tab.busy or self.tab.reloading:
            self._say("Please wait for the current operation to finish.")
            return
        self._planning = True
        self._say("Preparing edit…")

        def work(cancel):
            with self.tab.doc_lock:
                return build()

        self.tab.submit(work, self._plan_ready, self._plan_failed)

    def _plan_failed(self, err: Exception) -> None:
        self._planning = False
        if isinstance(err, EditRefused):
            self._inform("Cannot edit this content", str(err))
        else:
            log.warning("edit planning failed: %s", type(err).__name__)
            self._inform("Edit failed", f"The edit could not be prepared ({type(err).__name__}).")
        self._say("Edit not applied.")

    def _confirm_plan(self, plan: EditPlan) -> bool:
        if plan.mode in ("native",) and not plan.warnings:
            return True
        return bool(EditPlanDialog(plan, self.tab).exec())

    def _plan_ready(self, plan: EditPlan) -> None:
        self._planning = False
        if not self._confirm_plan(plan):
            self._say("Edit cancelled.")
            return
        try:
            self.session.commit(plan)
        except EditRefused as e:
            self._inform("Cannot edit this content", str(e))
            return
        self.deselect()
        self._say(f"{plan.title}: done ({plan.mode}).")

    def _inform(self, title: str, text: str) -> None:
        QMessageBox.warning(self.tab, title, text)

    # ------------------------------------------------------------------ markup tools (text-selection based)
    def _finish_markup(self) -> None:
        if self.tool not in MARKUP_TOOLS:
            return
        info = self.view.selection_info()
        if info is None:
            return
        page, a, b = info
        rects = self.tab.renderer.selection_rects_pdf(page, a, b)
        self.view.clear_selection()
        if not rects:
            return
        hl = self.tool == "highlight"
        self.session.add_object(Markup(self.tab.doc.page_key(page), self.tool, tuple(rects),
                                       self.options.markup_color, 0.4 if hl else 1.0),
                                {"highlight": "Highlight", "underline": "Underline", "strike": "Strikethrough"}[self.tool])

    # ------------------------------------------------------------------ properties panel
    def on_option_changed(self, name: str, value) -> None:
        if hasattr(self.options, name):
            setattr(self.options, name, value)

    def on_action(self, action: str) -> None:
        if action in ("split_ocr","merge_ocr"):
            obj=self.selected_object()
            if not isinstance(obj,TextBox) or obj.ocr_source is None or self.panel is None:
                return
            try:
                if action=="split_ocr":
                    editor=self.panel.tx_content
                    prefix=editor.toPlainText().encode("utf-16-le")[:editor.textCursor().position()*2]
                    position=len(prefix.decode("utf-16-le",errors="ignore"))
                    children=self.session.split_ocr_block(obj.id,position)
                    self.select(children[0])
                else:
                    candidates=[]
                    for other in self.session.layer.on_page(obj.page_key):
                        if not isinstance(other,TextBox) or other.id==obj.id or other.ocr_source is None:
                            continue
                        if min(obj.ocr_source[3],other.ocr_source[3])>max(obj.ocr_source[1],other.ocr_source[1]):
                            candidates.append(other)
                    candidates.sort(key=lambda other:abs(other.x0-obj.x0))
                    if not candidates:
                        raise ValueError("No neighbouring OCR blocks on this row.")
                    labels=[f"{other.text}  (x={other.x0:.1f} pt)" for other in candidates]
                    choice,accepted=QInputDialog.getItem(self.tab,"Merge OCR blocks","Neighbour:",labels,0,False)
                    if not accepted:
                        return
                    merged=self.session.merge_ocr_blocks(obj.id,candidates[labels.index(choice)].id)
                    self.select(merged)
            except ValueError as exc:
                self._inform("OCR segmentation",str(exc))
            return
        if action == "apply_image" and self.existing is not None and self.panel is not None:
            ex, rect = self.existing, self.panel.existing_image_rect()
            self._run_plan(lambda: self.session.plan_image_edit(ex.key, ex.page, ex.info, rect))
        elif action == "replace_image" and self.existing is not None:
            path = self._ask_image_path()
            loaded = self._load_image(path) if path else None
            if loaded is not None:
                ex = self.existing
                self._run_plan(lambda: self.session.plan_image_replace(ex.key, ex.page, ex.info, loaded[0]))
        elif action == "delete_existing":
            self.delete_selected()

    def on_object_changed(self, changes: dict) -> None:
        o = self.selected_object()
        if o is None:
            return
        if isinstance(o,TextBox) and o.ocr_source is not None:
            warning = None
            if changes.get("ocr_background") == "inpaint" and o.ocr_background != "inpaint":
                warning = "Local inpainting can alter details and create artifacts. Review the page preview before saving. Changes can be undone. Enable it?"
            if changes.get("ocr_allow_page_raster") and not self.session.page_raster_allowed(o.page_key):
                warning = "If local image replacement is unavailable, the affected page will become a raster image. Vector text and graphics on that page lose editability; other pages are preserved. Enable this fallback?"
            if warning and QMessageBox.question(self.tab,"Scan reconstruction",warning) != QMessageBox.StandardButton.Yes:
                self.panel.show_object(o)
                return
            if "ocr_allow_page_raster" in changes:
                self.session.set_page_raster_permission(o.page_key,bool(changes["ocr_allow_page_raster"]))
                changes={name:value for name,value in changes.items() if name!="ocr_allow_page_raster"}
                o=self.selected_object()
                if not changes or o is None:
                    return
        new = self._apply_changes(o, changes)
        if new != o:
            self.session.update_object(new, f"Edit {o.kind}", merge="prop:" + ",".join(sorted(changes)))

    def _apply_changes(self, o: EditObject, ch: dict) -> EditObject:
        geom = {k: ch[k] for k in ("x", "y", "w", "h") if k in ch}
        other = {k: v for k, v in ch.items() if k not in geom}
        names = {f.name for f in fields(o)}
        other = {k: v for k, v in other.items() if k in names and k not in ("id", "kind", "page_key")}
        if other:
            o = replace(o, **other)
        if geom and isinstance(o, (TextBox, ImageBox, Shape)):
            l, b, r, t = raw_rect(o)
            w, h = r - l, t - b
            if "x" in geom:
                l = geom["x"]
            if "y" in geom:
                b = geom["y"]
            if "w" in geom:
                nw = geom["w"]
                h = (h * nw / w) if isinstance(o, ImageBox) and o.lock_aspect and w else h
                w = nw
            if "h" in geom:
                nh = geom["h"]
                w = (w * nh / h) if isinstance(o, ImageBox) and o.lock_aspect and h and "w" not in geom else w
                h = nh
            o = with_rect(o, (l, b, l + w, b + h))
        if isinstance(o, TextBox) and ({"text", "size", "family", "bold", "italic", "line_spacing", "char_spacing", "horizontal_scale", "w", "h"} & set(ch)):
            o = fit_text_box(o, self.session.catalog)
        return o

    # ------------------------------------------------------------------ delete / copy / paste
    def delete_selected(self) -> bool:
        o = self.selected_object()
        if o is not None:
            self.session.remove_object(o.id)
            return True
        ex = self.existing
        if ex is None:
            return False
        if ex.kind == "image":
            self._run_plan(lambda: self.session.plan_image_delete(ex.key, ex.page, ex.info))
        else:
            self._run_plan(lambda: self.session.plan_text_edit(ex.key, ex.run, ""))
        return True

    def copy_selected(self) -> bool:
        o = self.selected_object()
        if o is None:
            return False
        self._clip = o
        self._say(f"Copied {o.kind}.")
        return True

    def paste_image(self, key=None, x=None, y=None) -> bool:
        img = QGuiApplication.clipboard().image()
        if not img.isNull():
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            if img.width() * img.height() > MAX_IMAGE_PIXELS or not img.save(buf, "PNG"):
                self._say("Could not paste the clipboard image.")
                return False
            data, width, height = bytes(buf.data()), img.width(), img.height()
            if len(data) > MAX_IMAGE_BYTES:
                self._say("Images larger than 50 MiB are not supported.")
                return False
            if key is not None:
                self._queue_image(key, x, y, (data, width, height))
                return True
            if self.flow is not None:
                draft = self.flow.draft
                x, y = draft.run.baseline[0], draft.run.bbox[1] - draft.leading
                self._queue_image(self.flow.key, x, y, (data, width, height))
                return True
            page = self.view.current_page
            crop = self.tab.doc.page_crop_box(page)
            self._place_image(page, crop[0] + 72, crop[3] - 72, data, width, height)
            return True
        return False

    def paste(self) -> bool:
        mime = QGuiApplication.clipboard().mimeData()
        if mime is not None and mime.hasImage():
            return self.paste_image()
        if self.flow is not None:
            return False
        page = self.view.current_page
        key = self.tab.doc.page_key(page)
        if self._clip is not None:
            o = moved(replace(self._clip, id=new_id(), page_key=key), 12.0, -12.0)
            if isinstance(o, TextBox) and o.ocr_source is not None:
                o = replace(o, ocr_source=None, ocr_original=None, ocr_initial_rect=None, origin="new")
            self.session.add_object(o, f"Paste {o.kind}")
            self.select(o)
            return True
        return False
