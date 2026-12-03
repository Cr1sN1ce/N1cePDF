"""File home with locally rendered previews of recent PDFs."""
from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from ..core.pdfium_lock import locked
from ..services.recent import RecentFiles
from .icons import make_icon
from .tasks import TaskRunner

_ROLE = Qt.ItemDataRole.UserRole
_PREVIEW = QSize(144, 164)


@locked
def _preview(path: str, cancel):
    if cancel.is_set():
        return None
    try:
        with pdfium.PdfDocument(path) as doc:
            if not len(doc):
                return None
            page = doc[0]
            try:
                width, height = page.get_size()
                if min(width, height) <= 0:
                    return None
                scale = min(288 / width, 328 / height)
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil().convert("RGB")
                    return image.width, image.height, image.tobytes()
                finally:
                    bitmap.close()
            finally:
                page.close()
    except (OSError, pdfium.PdfiumError):
        return None


class WelcomeWidget(QWidget):
    open_requested = Signal()
    blank_requested = Signal()
    recent_requested = Signal(str)
    return_requested = Signal()

    def __init__(self, recent: RecentFiles, runner: TaskRunner, parent: QWidget | None = None):
        super().__init__(parent)
        self._recent = recent
        self._runner = runner
        self._entries = None
        self._icons = {}
        self._jobs = {}
        self._items = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 24, 32, 24)
        outer.setSpacing(14)
        header = QHBoxLayout()
        title = QLabel("Files")
        title.setStyleSheet("font-size: 32px; font-weight: 600;")
        header.addWidget(title)
        header.addStretch()
        self.return_button = QPushButton("Back to document")
        self.return_button.clicked.connect(self.return_requested)
        header.addWidget(self.return_button)
        outer.addLayout(header)

        actions = QHBoxLayout()
        color = self.palette().windowText().color().name()
        self.open_button = QPushButton(make_icon("open", "white"), "Open PDFs…")
        self.open_button.setObjectName("openPdfs")
        self.blank_button = QPushButton(make_icon("logo", color), "Create blank PDF")
        for button in (self.open_button, self.blank_button):
            button.setMinimumHeight(42)
            actions.addWidget(button)
        actions.addStretch()
        outer.addLayout(actions)
        self.open_button.clicked.connect(self.open_requested)
        self.blank_button.clicked.connect(self.blank_requested)
        outer.addWidget(QLabel("Choose files or drop PDFs here to open them."))

        recent_header = QHBoxLayout()
        self.recent_label = QLabel("Recent documents")
        self.recent_label.setStyleSheet("font-size: 18px; font-weight: 600;")
        recent_header.addWidget(self.recent_label)
        recent_header.addStretch()
        self.search = QLineEdit()
        self.search.setAccessibleName("Search recent documents")
        self.search.setPlaceholderText("Search recent files")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        recent_header.addWidget(self.search)
        self.clear_button = QPushButton("Clear history")
        self.clear_button.clicked.connect(self._clear)
        recent_header.addWidget(self.clear_button)
        outer.addLayout(recent_header)

        self.recent_list = QListWidget()
        self.recent_list.setAccessibleName("Recent documents")
        self.recent_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.recent_list.setMovement(QListWidget.Movement.Static)
        self.recent_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.recent_list.setLayoutMode(QListWidget.LayoutMode.Batched)
        self.recent_list.setGridSize(QSize(192, 218))
        self.recent_list.setIconSize(_PREVIEW)
        self.recent_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.recent_list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.recent_list.itemClicked.connect(self._activate)
        self.recent_list.itemActivated.connect(self._activate)
        self._empty = QLabel()
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        outer.addWidget(self.recent_list, 1)
        outer.addWidget(self._empty, 1)
        self.setStyleSheet("""
            QPushButton { padding: 6px 14px; }
            QPushButton#openPdfs { background: #315bd5; color: white; border: 1px solid #6686ef;
                                   border-radius: 6px; font-weight: 600; }
            QPushButton#openPdfs:hover { background: #294fbf; }
            QPushButton#openPdfs:focus { border: 2px solid white; }
            QLineEdit { padding: 6px 8px; }
            QListWidget { border: 1px solid palette(alternate-base); border-radius: 8px; padding: 6px; }
            QListWidget::item { padding: 10px; border-radius: 6px; }
            QListWidget::item:hover { background: palette(alternate-base); }
            QListWidget::item:selected { background: palette(highlight); color: palette(highlighted-text); }
        """)
        self._placeholder = make_icon("logo", color, 80)
        self.refresh()

    def refresh(self) -> None:
        entries = []
        for path in self._recent.list():
            try:
                stat = Path(path).stat()
            except OSError:
                continue
            entries.append((path, stat.st_mtime_ns, stat.st_size))
        if entries == self._entries:
            return
        self._entries = entries
        for key in list(self._jobs):
            if key not in entries:
                self._jobs.pop(key).cancel()
        self._icons = {key: icon for key, icon in self._icons.items() if key in entries}
        self.recent_list.clear()
        self._items.clear()
        for key in entries:
            path = key[0]
            item = QListWidgetItem(self._icons.get(key, self._placeholder), Path(path).name)
            item.setToolTip(path)
            item.setData(_ROLE, path)
            self.recent_list.addItem(item)
            self._items[key] = item
            if key not in self._jobs and key not in self._icons:
                self._jobs[key] = self._runner.submit(
                    lambda cancel, path=path: _preview(path, cancel),
                    lambda result, key=key: self._preview_ready(key, result),
                    lambda _error, key=key: self._preview_ready(key, None))
        self._filter()

    def _preview_ready(self, key, result) -> None:
        self._jobs.pop(key, None)
        item = self._items.get(key)
        if item is None:
            return
        icon = self._placeholder
        if result is not None:
            width, height, pixels = result
            image = QImage(pixels, width, height, width * 3, QImage.Format.Format_RGB888)
            icon = QIcon(QPixmap.fromImage(image))
        self._icons[key] = icon
        item.setIcon(icon)

    def _filter(self) -> None:
        query = self.search.text().strip().casefold()
        visible = False
        for item in self._items.values():
            match = query in item.data(_ROLE).casefold()
            item.setHidden(not match)
            visible |= match
        self.recent_list.setVisible(visible)
        self._empty.setVisible(not visible)
        self._empty.setText("No files match your search." if self._items else "PDFs you open will appear here.")
        self.search.setEnabled(bool(self._items))
        self.clear_button.setEnabled(bool(self._items))

    def _activate(self, item: QListWidgetItem) -> None:
        self.recent_requested.emit(item.data(_ROLE))

    def _clear(self) -> None:
        self._recent.clear()
        self.search.clear()
        self.refresh()
