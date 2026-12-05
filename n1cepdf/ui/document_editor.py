"""Reconstruct supported text-only PDFs in a continuous rich-text workspace."""
from __future__ import annotations

import html
import os
import tempfile
import uuid
from html.parser import HTMLParser
from pathlib import Path

import pikepdf
from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QSizeF, Qt, QUrl
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QImage, QPageLayout, QPageSize, QPdfWriter,
                           QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument,
                           QTextFrameFormat, QTextImageFormat, QTextLength, QTextListFormat, QTextTableFormat)
from PySide6.QtWidgets import (QColorDialog, QDialog, QDialogButtonBox, QFileDialog,
                               QFontComboBox, QInputDialog, QLabel, QMessageBox,
                               QSpinBox, QTextEdit, QToolBar, QVBoxLayout)

from ..edit.session import default_style
from ..edit.document_sections import DocumentImage, compose_section
from ..edit.pdfium_edit import EditRefused
from ..edit.structured_text import Table, reconstructed_paragraphs
from ..edit.image_import import IMAGE_EXTENSIONS, IMAGE_FILTER, MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, ImageImportError, read_image
from ..runtime import resource_path
from ..core.renderer import PageRenderer


def _paper_layout() -> QPageLayout:
    return QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
                       QMarginsF(18, 18, 18, 18), QPageLayout.Unit.Millimeter)


class _ClipboardHTML(HTMLParser):
    tags = frozenset(("p", "div", "br", "span", "b", "strong", "i", "em", "u", "s", "strike",
                      "ul", "ol", "li", "h1", "h2", "h3", "blockquote", "sub", "sup"))
    css = frozenset(("color", "background-color", "font-family", "font-size", "font-weight",
                     "font-style", "text-decoration", "text-align"))

    def __init__(self):
        super().__init__()
        self.parts = []
        self.suppressed = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("head", "script", "style"):
            self.suppressed += 1
        if self.suppressed or tag not in self.tags:
            return
        style = next((value for name, value in attrs if name == "style"), "") or ""
        allowed = []
        for declaration in style.split(";"):
            name, _, value = declaration.partition(":")
            name, value = name.strip().lower(), value.strip()
            if name in self.css and all(ch.isalnum() or ch in " #,.-%_'\"" for ch in value):
                allowed.append(f"{name}:{value}")
        attr = f' style="{html.escape(";".join(allowed), quote=True)}"' if allowed else ""
        self.parts.append(f"<{tag}{attr}>")

    def handle_endtag(self, tag):
        if tag in ("head", "script", "style"):
            self.suppressed = max(0, self.suppressed - 1)
        elif not self.suppressed and tag in self.tags and tag != "br":
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.suppressed:
            self.parts.append(html.escape(data))


class _RichText(QTextEdit):
    def add_image(self, data: bytes, width: int, height: int):
        image = QImage.fromData(data)
        if image.isNull():
            raise ImageImportError("Qt could not read the image.")
        name = f"n1cepdf-image:{uuid.uuid4().hex}"
        self.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
        fmt = QTextImageFormat()
        fmt.setName(name)
        scale = min(1.0, 500 / width, 650 / height)
        fmt.setWidth(width * scale)
        fmt.setHeight(height * scale)
        self.textCursor().insertImage(fmt)

    def canInsertFromMimeData(self, source):
        return source.hasText() or source.hasHtml() or source.hasImage() or any(
            url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS for url in source.urls())

    def insertFromMimeData(self, source):
        if source.hasImage() and not source.hasText():
            try:
                image = source.imageData()
                if not isinstance(image, QImage) or image.isNull() or image.width() * image.height() > MAX_IMAGE_PIXELS:
                    raise ImageImportError("The clipboard image is invalid or too large.")
                buffer = QBuffer()
                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                if not image.save(buffer, "PNG") or buffer.size() > MAX_IMAGE_BYTES:
                    raise ImageImportError("Could not encode the clipboard image within 50 MiB.")
                self.add_image(bytes(buffer.data()), image.width(), image.height())
            except ImageImportError as error:
                QMessageBox.warning(self, "Image could not be inserted", str(error))
        elif source.hasUrls() and any(url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS
                                     for url in source.urls()):
            for url in source.urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS:
                    self.add_image_file(url.toLocalFile())
        elif source.hasHtml():
            parser = _ClipboardHTML()
            try:
                parser.feed(source.html())
                parser.close()
            except (ValueError, AssertionError):
                self.insertPlainText(source.text())
            else:
                self.insertHtml("".join(parser.parts))
        elif source.hasText():
            self.insertPlainText(source.text())

    def add_image_file(self, path):
        try:
            self.add_image(*read_image(path))
        except (OSError, ImageImportError) as error:
            QMessageBox.warning(self, "Image could not be inserted", str(error))


def export_text_document(document, destination: Path, section=None) -> None:
    """Render searchable PDF text, validate the temporary file, then replace atomically."""
    handle, path = tempfile.mkstemp(prefix=".n1cepdf-", suffix=".pdf", dir=destination.parent)
    os.close(handle)
    staged = None
    try:
        writer = QPdfWriter(path)
        writer.setResolution(96)
        writer.setPageLayout(_paper_layout())
        writer.setCreator("N1cePDF")
        printable = document.clone()
        printable.setPageSize(QSizeF(writer.pageLayout().paintRectPixels(96).size()))
        printable.print_(writer)
        del writer
        with pikepdf.open(path) as pdf:
            if not pdf.pages:
                raise ValueError("The exported document contains no pages.")
        if document.toPlainText().replace("\ufffc", "").strip():
            renderer = PageRenderer(Path(path).read_bytes())
            try:
                if not any(renderer.page_text(page).strip() for page in range(len(renderer))):
                    raise ValueError("The exported PDF has no searchable text.")
            finally:
                renderer.close()
        if section is not None:
            staged = Path(path).with_suffix(".section.pdf")
            compose_section(section, path, staged)
        os.replace(staged or path, destination)
    finally:
        Path(path).unlink(missing_ok=True)
        if staged is not None:
            staged.unlink(missing_ok=True)


class RichDocumentEditor(QDialog):
    def __init__(self, parent, source: Path | None, pages=(), *, section=None, start_page=None):
        super().__init__(parent)
        self.source = source
        self.section = section
        self.output = None
        self.setWindowTitle("N1cePDF · Document Editing")
        self.resize(900, 680)
        layout = QVBoxLayout(self)
        self.editor = _RichText()
        for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"):
            QFontDatabase.addApplicationFont(str(resource_path(Path("assets/fonts") / name)))
        self.editor.document().setDefaultFont(QFont("DejaVu Sans", 12))
        self.editor.setStyleSheet("QTextEdit { background: #ffffff; color: #18191b; }")
        self.editor.setAccessibleName("Continuous document editor")
        self.editor.setTabChangesFocus(False)
        self.editor.document().setDocumentMargin(24)
        self.editor.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
        self.editor.setLineWrapColumnOrWidth(_paper_layout().paintRectPixels(96).width())
        bar = QToolBar()
        layout.addWidget(bar)
        family = QFontComboBox()
        family.setAccessibleName("Font family")
        family.activated.connect(lambda: self._format(lambda fmt: fmt.setFontFamilies([family.currentFont().family()])))
        bar.addWidget(family)
        size = QSpinBox()
        size.setRange(6, 144)
        size.setValue(12)
        size.setAccessibleName("Font size")
        size.editingFinished.connect(lambda: self._format(lambda fmt: fmt.setFontPointSize(size.value())))
        bar.addWidget(size)
        for label, read, change in (
                ("Bold", lambda f: f.fontWeight() >= QFont.Weight.Bold,
                 lambda f, on: f.setFontWeight(QFont.Weight.Bold if on else QFont.Weight.Normal)),
                ("Italic", QTextCharFormat.fontItalic, QTextCharFormat.setFontItalic),
                ("Underline", QTextCharFormat.fontUnderline, QTextCharFormat.setFontUnderline),
                ("Strikeout", QTextCharFormat.fontStrikeOut, QTextCharFormat.setFontStrikeOut)):
            action = bar.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda on, fn=change: self._format(lambda fmt: fn(fmt, on)))
            self.editor.currentCharFormatChanged.connect(lambda fmt, a=action, get=read: a.setChecked(get(fmt)))
        bar.addSeparator()
        for label, alignment in (("Left", Qt.AlignmentFlag.AlignLeft), ("Center", Qt.AlignmentFlag.AlignHCenter),
                                 ("Right", Qt.AlignmentFlag.AlignRight), ("Justify", Qt.AlignmentFlag.AlignJustify)):
            bar.addAction(label, lambda _checked=False, flag=alignment: self.editor.setAlignment(flag))
        extra = QToolBar()
        layout.addWidget(extra)
        extra.addAction("Text color", lambda: self._color(False))
        extra.addAction("Highlight", lambda: self._color(True))
        extra.addAction("Bullets", lambda: self._list(QTextListFormat.Style.ListDisc))
        extra.addAction("Numbering", lambda: self._list(QTextListFormat.Style.ListDecimal))
        extra.addAction("Paragraph spacing", self._spacing)
        extra.addAction("Find and replace", self._replace)
        extra.addAction("Insert image", self._insert_image)
        extra.addAction("Insert table", self._insert_table)
        extra.addAction("Undo", self.editor.undo)
        extra.addAction("Redo", self.editor.redo)
        self.editor.currentCharFormatChanged.connect(
            lambda fmt: (family.setCurrentFont(fmt.font()), size.setValue(round(fmt.fontPointSize() or 12))))
        if section is None:
            hint = "Document Editing · Save changes to a separate PDF."
        else:
            hint = (f"Document Editing · Source pages {section.start + 1}–{section.start + len(section.pages)}. "
                    "Other pages stay in the PDF copy.")
        layout.addWidget(QLabel(hint))
        layout.addWidget(self.editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("Save PDF copy…", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        cursor = self.editor.textCursor()
        groups = [p.nodes for p in section.pages] if section is not None else [reconstructed_paragraphs(pages)]
        first, start_position = True, 0
        for i, group in enumerate(groups):
            for j, node in enumerate(group):
                if not first:
                    cursor.insertBlock()
                first = False
                if section is not None and section.start + i == start_page and j == 0:
                    start_position = cursor.position()
                if isinstance(node, Table):
                    table = self._make_table(cursor, len(node.cells), len(node.cells[0]), node.bordered)
                    for row, column, height, width in node.merges:
                        table.mergeCells(row, column, height, width)
                    for row, cells in enumerate(node.cells):
                        for column, spans in enumerate(cells):
                            self._insert_spans(table.cellAt(row, column).firstCursorPosition(), spans)
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                elif isinstance(node, DocumentImage):
                    self.editor.setTextCursor(cursor)
                    self.editor.add_image(node.data, node.width, node.height)
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                else:
                    self._insert_spans(cursor, node.spans)
        cursor.setPosition(start_position)
        self.editor.setTextCursor(cursor)
        self.editor.document().clearUndoRedoStacks()
        self.editor.document().setModified(False)
        self.editor.setFocus()

    def _format(self, apply):
        fmt = QTextCharFormat()
        apply(fmt)
        self.editor.mergeCurrentCharFormat(fmt)
        self.editor.setFocus()

    def _insert_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Insert image", "", IMAGE_FILTER)
        if path:
            self.editor.add_image_file(path)
        self.editor.setFocus()

    @staticmethod
    def _insert_spans(cursor, spans):
        for span in spans:
            style = default_style(span.source)
            fmt = QTextCharFormat()
            fmt.setFontFamilies([style.family])
            fmt.setFontPointSize(style.size)
            fmt.setForeground(QColor.fromRgbF(*style.color))
            fmt.setFontWeight(QFont.Weight.Bold if style.bold else QFont.Weight.Normal)
            fmt.setFontItalic(style.italic)
            if span.href:
                fmt.setAnchor(True)
                fmt.setAnchorHref(span.href)
                fmt.setFontUnderline(True)
            cursor.insertText(span.text, fmt)

    @staticmethod
    def _make_table(cursor, rows, columns, bordered=True):
        fmt = QTextTableFormat()
        fmt.setBorder(1 if bordered else 0)
        if not bordered:
            fmt.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
            fmt.setColumnWidthConstraints([QTextLength(QTextLength.Type.PercentageLength, 100 / columns)
                                           for _ in range(columns)])
        fmt.setBorderBrush(QColor("#52606e"))
        fmt.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        fmt.setBorderCollapse(True)
        fmt.setCellPadding(5)
        fmt.setCellSpacing(0)
        return cursor.insertTable(rows, columns, fmt)

    def _insert_table(self):
        rows, ok = QInputDialog.getInt(self, "Insert table", "Rows", 3, 1, 100)
        if not ok:
            return
        columns, ok = QInputDialog.getInt(self, "Insert table", "Columns", 2, 1, 32)
        if ok:
            table = self._make_table(self.editor.textCursor(), rows, columns)
            self.editor.setTextCursor(table.cellAt(0, 0).firstCursorPosition())
            self.editor.setFocus()

    def _color(self, background):
        color = QColorDialog.getColor(parent=self)
        if color.isValid():
            self._format(lambda fmt: fmt.setBackground(color) if background else fmt.setForeground(color))

    def _list(self, style):
        fmt = QTextListFormat()
        fmt.setStyle(style)
        self.editor.textCursor().createList(fmt)
        self.editor.setFocus()

    def _spacing(self):
        value, ok = QInputDialog.getInt(self, "Paragraph spacing", "Points after paragraph", 6, 0, 72)
        if ok:
            fmt = QTextBlockFormat()
            fmt.setBottomMargin(value)
            self.editor.textCursor().mergeBlockFormat(fmt)

    def _replace(self):
        find, ok = QInputDialog.getText(self, "Find and replace", "Find")
        if not ok or not find:
            return
        replacement, ok = QInputDialog.getText(self, "Find and replace", "Replace all with")
        if not ok:
            return
        document = self.editor.document()
        cursor = QTextCursor(document)
        cursor.beginEditBlock()
        position = 0
        while not (match := document.find(find, position)).isNull():
            match.insertText(replacement)
            position = match.position()
        cursor.endEditBlock()

    def reject(self):
        if self.editor.document().isModified():
            answer = QMessageBox.question(self, "Discard document edits?", "Close the editor without saving a PDF copy?",
                                          QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                                          QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Discard:
                return
        super().reject()

    def _save(self):
        suggested = self.source.with_name(f"{self.source.stem}-edited.pdf") if self.source else Path("edited.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Save reconstructed PDF", str(suggested), "PDF (*.pdf)")
        if not path:
            return
        destination = Path(path).with_suffix(".pdf")
        if self.source and (destination.resolve() == self.source.resolve()
                            or (destination.exists() and self.source.exists() and destination.samefile(self.source))):
            QMessageBox.warning(self, "Choose another file", "Save the reconstructed document to a separate PDF.")
            return
        try:
            export_text_document(self.editor.document(), destination, self.section)
        except (OSError, ValueError, pikepdf.PdfError, EditRefused) as error:
            QMessageBox.warning(self, "PDF could not be saved", str(error))
            return
        self.output = destination
        self.accept()
