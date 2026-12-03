"""Qt controls placed in the PDF widget rectangle while a form field is edited."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, Qt, QTimer
from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit


class FieldEditor(QObject):
    def __init__(self, controller, page, hit):
        super().__init__(controller)
        self.owner, self.page, self.hit = controller, page, hit
        self.view = controller.view
        parent = self.view.viewport()
        if hit.kind == "choice":
            self.widget = QComboBox(parent)
            self.widget.setEditable(hit.editable_choice)
            for label, value in hit.choices:
                self.widget.addItem(label, value)
            self.widget.setCurrentIndex(self.widget.findData(hit.value))
            if hit.editable_choice and self.widget.currentIndex() < 0:
                self.widget.setEditText(hit.value)
            self.widget.activated.connect(lambda _: self.finish())
        elif hit.multiline:
            self.widget = QPlainTextEdit(hit.value, parent)
        else:
            self.widget = QLineEdit(hit.value, parent)
            if hit.max_length is not None:
                self.widget.setMaxLength(hit.max_length)
            self.widget.selectAll()
        self.widget.setObjectName("pdfFormFieldEditor")
        self.widget.setAccessibleName(hit.name)
        self.widget.installEventFilter(self)
        if isinstance(self.widget, QComboBox) and self.widget.lineEdit() is not None:
            self.widget.lineEdit().installEventFilter(self)
        self._revision = controller.tab.doc.revision
        self._closed = False
        self.view.layout_changed.connect(self.place)
        self.view.verticalScrollBar().valueChanged.connect(self.place)
        self.view.horizontalScrollBar().valueChanged.connect(self.place)
        self.place()
        self.widget.show()
        self.widget.setFocus()
        if isinstance(self.widget, QComboBox) and not hit.editable_choice:
            QTimer.singleShot(0, self._show_choices)

    def _show_choices(self):
        if not self._closed:
            self.widget.showPopup()
            popup = self.widget.view()
            popup.installEventFilter(self)

    def place(self):
        if self._closed:
            return
        transform = self.owner.overlay.transform(self.page)
        x, y, w, h = transform.rect_to_px(self.hit.rect)
        origin = self.view.mapFromScene(self.view.page_item(self.page).mapToScene(QPointF(x, y)))
        self.widget.move(origin)
        self.widget.resize(max(70, round(w)), max(24, round(h)))

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusOut and isinstance(watched, QLineEdit) and isinstance(self.widget, QLineEdit):
            QTimer.singleShot(0, self.finish)
        if event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            key = event.key()
            mods = event.modifiers()
            enter = key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            cancel = key == Qt.Key.Key_Escape
            commit = enter and (not self.hit.multiline or mods & Qt.KeyboardModifier.ControlModifier)
            if event.type() == QEvent.Type.ShortcutOverride:
                if cancel or enter or not (mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)):
                    event.accept()
                    return True
            elif cancel:
                self.close()
                return True
            elif commit and not (isinstance(self.widget, QComboBox) and self.widget.view().isVisible()):
                self.finish()
                return True
        return False

    def finish(self):
        if self._closed:
            return True
        if self.owner.tab.doc.revision != self._revision:
            self.close()
            return False
        if isinstance(self.widget, QComboBox):
            value = self.widget.currentData()
            if self.hit.editable_choice and (value is None or self.widget.currentText() != self.widget.itemText(
                    self.widget.currentIndex())):
                value = self.widget.currentText()
        elif isinstance(self.widget, QPlainTextEdit):
            value = self.widget.toPlainText()
        else:
            value = self.widget.text()
        if value is None or value == self.hit.value:
            self.close()
            return True
        if self.owner.fill_field(self.hit, value, self.close):
            return True
        self.widget.setFocus()
        return False

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.view.layout_changed.disconnect(self.place)
        self.view.verticalScrollBar().valueChanged.disconnect(self.place)
        self.view.horizontalScrollBar().valueChanged.disconnect(self.place)
        self.widget.hide()
        self.widget.deleteLater()
        self.owner.field_editor = None
        self.owner.tab.state_changed.emit()
        self.deleteLater()

