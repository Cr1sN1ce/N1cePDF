"""Inline editor and transient page preview for paragraph reflow."""
from __future__ import annotations

from dataclasses import replace

from PIL import Image, ImageDraw

from PySide6.QtCore import QEvent, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPalette, QPixmap
from PySide6.QtWidgets import (QFrame, QGraphicsPixmapItem, QHBoxLayout, QLabel, QPushButton, QScrollArea, QTextEdit, QVBoxLayout,
                               QWidget)

from ..core.renderer import PageRenderer
from ..edit.flow_text import FlowPage, ReflowSwap
from ..edit.session import EditPlan, EditRefused


class _ParagraphEdit(QTextEdit):
    accept_requested = Signal()
    cancel_requested = Signal()
    image_pasted = Signal()

    def canInsertFromMimeData(self, source):
        return source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if source.hasImage() and not source.hasText():
            self.image_pasted.emit()
        else:
            super().insertFromMimeData(source)

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape) or not (
                    event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
                event.accept()
                return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
        elif (event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
              and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.accept_requested.emit()
        else:
            super().keyPressEvent(event)


class InlineFlow:
    def __init__(self, controller, draft: FlowPage, revision: int, click):
        self.owner = controller
        self.tab, self.view = controller.tab, controller.view
        self.draft, self.revision = draft, revision
        self.page = draft.run.page
        self.key = self.tab.doc.page_key(self.page)
        self._closed = False
        self._job = None
        self._serial = 0
        self._committing = False
        self._initial_cursor = click
        self.continuations = QScrollArea(self.view.viewport())
        self.continuations.setWidgetResizable(True)
        self.continuations.hide()

        self.editor = _ParagraphEdit(self.view.viewport())
        self.editor.setObjectName("inlineFlowEditor")
        self.editor.setAccessibleName("Edit paragraph on page")
        self.editor.setAcceptRichText(False)
        self.editor.setFrameStyle(QFrame.Shape.NoFrame)
        self.editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.editor.document().setDocumentMargin(0)
        palette = self.editor.palette()
        palette.setColor(QPalette.ColorRole.Base, Qt.GlobalColor.white)
        palette.setColor(QPalette.ColorRole.Text, QColor.fromRgbF(*draft.style.color))
        self.editor.setPalette(palette)
        self.editor.setPlainText(draft.text)

        self.controls = QWidget(self.view.viewport())
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 0)
        apply = QPushButton("Apply reflow")
        apply.setToolTip("Apply reflow (Ctrl+Enter)")
        cancel = QPushButton("Cancel")
        row.addWidget(apply)
        row.addWidget(cancel)
        apply.clicked.connect(lambda: self.apply())
        cancel.clicked.connect(controller.cancel_flow)
        self.editor.accept_requested.connect(self.apply)
        self.editor.cancel_requested.connect(controller.cancel_flow)
        self.editor.image_pasted.connect(controller.paste)
        self.editor.textChanged.connect(self.changed)

        self.preview = QGraphicsPixmapItem(self.view.page_item(self.page))
        self.preview.setZValue(5)
        self.preview.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.timer = QTimer(self.controls)
        self.timer.setSingleShot(True)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._refresh)
        self.view.layout_changed.connect(self._place)
        self.view.verticalScrollBar().valueChanged.connect(self._place)
        self.view.horizontalScrollBar().valueChanged.connect(self._place)
        self._place()
        self.editor.setFocus()
        self.changed()

    def _place(self):
        if self._closed:
            return
        transform = self.owner.overlay.transform(self.page)
        item = self.view.page_item(self.page)
        scale = transform.height_px / (transform.crop[3] - transform.crop[1])
        style = self.draft.style
        font = QFont(style.family)
        font.setBold(style.bold)
        font.setItalic(style.italic)
        font.setPixelSize(max(1, round(style.size * scale)))
        font.setStretch(max(1, min(4000, round(style.horizontal_scale))))
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, style.char_spacing * scale * style.horizontal_scale / 100)
        if font != self.editor.font():
            self.editor.setFont(font)
        fm = QFontMetrics(font)
        x, y = transform.to_px(*self.draft.run.baseline)
        origin = self.view.mapFromScene(item.mapToScene(QPointF(x, y - fm.ascent())))
        width = max(1, round(self.draft.width * scale))
        height = max(fm.height(), round(self.editor.document().size().height()))
        _, page_bottom = transform.to_px(transform.crop[0], transform.crop[1])
        height = min(height, max(1, round(page_bottom - y + fm.ascent())))
        self.editor.move(origin)
        self.editor.resize(width, height)
        height = max(fm.height(), round(self.editor.document().size().height()))
        self.editor.resize(width, min(height, max(1, round(page_bottom - y + fm.ascent()))))
        self.editor.show()
        if not self.preview.pixmap().isNull():
            self.preview.setScale(item.rect().width() / self.preview.pixmap().width())
        self.controls.adjustSize()
        self.controls.move(max(0, self.view.viewport().width() - self.controls.width() - 12), 8)
        self.controls.show()
        self.controls.raise_()
        side = self.view.viewport().size()
        panel_width = min(245, max(155, side.width() // 3))
        self.continuations.setGeometry(side.width() - panel_width - 12, 47,
                                       panel_width, max(80, side.height() - 60))
        if self._initial_cursor is not None:
            px, py = self._initial_cursor
            line = min(self.draft.lines, key=lambda r: abs(r.baseline[1] + r.font_size * .3 - py))
            text = line.text.strip()
            before = self.draft.lines[:self.draft.lines.index(line)]
            offset = sum(len(r.text.strip() + " ") for r in before)
            target = (px - line.baseline[0]) * scale
            nearest = min(range(len(text) + 1), key=lambda n: abs(fm.horizontalAdvance(text[:n]) - target))
            cursor = self.editor.textCursor()
            cursor.setPosition(len(self.draft.text[:offset + nearest].encode("utf-16-le")) // 2)
            self.editor.setTextCursor(cursor)
            self._initial_cursor = None

    def changed(self):
        self._serial += 1
        self._place()
        self.timer.start()

    def _refresh(self):
        if self._closed or self._job is not None or self._committing:
            return
        serial = self._serial
        value = self.editor.toPlainText()
        transform = self.owner.overlay.transform(self.page)
        width = transform.width_px
        scale = min(2.5, max(.5, width / (transform.crop[2] - transform.crop[0])))
        draft, catalog, page = self.draft, self.tab.session.catalog, self.page

        def work(cancel):
            result = draft.build(value, catalog, preview=True)
            if cancel.is_set():
                return None
            renderer = PageRenderer(result.data, workers=1)
            try:
                extras = result.continuation_count
                def render(index, zoom):
                    rendered = renderer.render_sync(index, zoom)
                    links = [(rect, move.dy) for move in result.annotations
                             if move.page_offset == index - page for rect in ((move.rect,) if move.rect is not None and move.band.links else move.band.links)]
                    if not links:
                        return rendered
                    left, bottom, right, top = draft.crop
                    sx = rendered.width / (right - left)
                    sy = rendered.height / (top - bottom)
                    image = Image.frombytes("RGB", (rendered.width, rendered.height), rendered.rgb)
                    draw = ImageDraw.Draw(image)
                    for (x1, y1, x2, y2), dy in links:
                        draw.rectangle(((x1 - left) * sx, (top - y2 - dy) * sy,
                                        (x2 - left) * sx, (top - y1 - dy) * sy),
                                       outline=(42, 92, 224))
                    return replace(rendered, rgb=image.tobytes())

                following = [render(i, .6) for i in range(page + 1, page + extras + 1)]
                return render(page, scale), following, result.note
            finally:
                renderer.close()

        def done(result=None, error=None):
            self._job = None
            if self._closed or self._committing:
                return
            if serial != self._serial:
                self.timer.start(0)
                return
            if error is not None:
                self.owner._say(str(error) if isinstance(error, EditRefused) else "Could not preview reflow.")
                return
            if result is not None:
                rendered, following, note = result
                image = QImage(rendered.rgb, rendered.width, rendered.height, rendered.width * 3,
                               QImage.Format.Format_RGB888)
                self.preview.setPixmap(QPixmap.fromImage(image))
                self.preview.setScale(self.view.page_item(page).rect().width() / rendered.width)
                self._show_continuations(following)
                if not self.editor.styleSheet():
                    self.editor.setStyleSheet("QTextEdit { background: transparent; }")
                    self.editor.viewport().setAutoFillBackground(False)
                self.owner._say(note or "Reflow preview · Apply with Ctrl+Enter · Cancel with Esc")

        self._job = self.tab.submit(work, done, lambda error: done(error=error))

    def _show_continuations(self, pages):
        if not pages:
            self.continuations.hide()
            return
        panel = QWidget()
        layout = QVBoxLayout(panel)
        for number, page in enumerate(pages, start=self.page + 2):
            layout.addWidget(QLabel(f"Page {number} · preview"))
            label = QLabel()
            image = QImage(page.rgb, page.width, page.height, page.width * 3, QImage.Format.Format_RGB888)
            label.setPixmap(QPixmap.fromImage(image).scaledToWidth(135, Qt.TransformationMode.SmoothTransformation))
            layout.addWidget(label, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()
        self.continuations.setWidget(panel)
        self.continuations.show()
        self.continuations.raise_()

    def apply(self, callback=None):
        if self._committing:
            return False
        value = self.editor.toPlainText()
        if value == self.draft.text:
            self.owner.cancel_flow()
            if callback:
                callback()
            return True
        self._committing = True
        self.editor.setReadOnly(True)
        self.timer.stop()
        if self._job is not None:
            self._job.cancel()
        draft, catalog = self.draft, self.tab.session.catalog

        def done(result):
            session = self.tab.session
            plan = EditPlan("Reflow text", "replace", self.key, self.revision,
                            draft.run.text, value,
                            build=lambda: [ReflowSwap(session, self.key, result)])
            self.owner.cancel_flow()
            try:
                session.commit(plan)
            except EditRefused as exc:
                self.owner._say(str(exc))
                return
            if callback:
                callback()

        def failed(error):
            self._job = None
            self._committing = False
            self.editor.setReadOnly(False)
            self.editor.setFocus()
            self.owner._say(str(error) if isinstance(error, EditRefused) else "Could not apply reflow.")

        self._job = self.tab.submit(lambda _cancel: draft.build(value, catalog), done, failed)
        return True

    def close(self):
        self._closed = True
        self.timer.stop()
        if self._job is not None:
            self._job.cancel()
        self.view.layout_changed.disconnect(self._place)
        self.view.verticalScrollBar().valueChanged.disconnect(self._place)
        self.view.horizontalScrollBar().valueChanged.disconnect(self._place)
        scene = self.preview.scene()
        if scene is not None:
            scene.removeItem(self.preview)
        for widget in (self.editor, self.controls, self.continuations):
            widget.hide()
            widget.deleteLater()

