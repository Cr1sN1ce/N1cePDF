"""One rich-text workspace for consecutive supported tagged paragraphs."""
from __future__ import annotations

from pathlib import Path
import base64
import io
from uuid import uuid4

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QColor, QFont, QImage, QPixmap, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, QTextImageFormat
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QLabel, QPushButton, QScrollArea, QTextEdit, QVBoxLayout, QWidget

from ..edit.pdfium_edit import EditRefused
from ..edit.session import default_style
from ..edit.tagged_sections import write_tagged_section

_TAG = QTextCharFormat.Property.UserProperty + 1


class TaggedEditor(QDialog):
    def __init__(self, parent, path, section, submit, draft=None):
        super().__init__(parent)
        self.path, self.section, self.submit = path, section, submit
        self.output = None
        self.project_path = path if draft is not None else None
        self.images = {}
        self._preview_job = None
        self._preview_timer = QTimer(self, singleShot=True, interval=450)
        self._preview_timer.timeout.connect(self.refresh_table_preview)
        self.setWindowTitle("N1cePDF · Continuous tagged text")
        self.resize(850, 620)
        layout = QVBoxLayout(self)
        self.page_label = QLabel()
        layout.addWidget(self.page_label)
        protected = sum(p.marker is None for p in section.paragraphs)
        coverage = QLabel(f"{protected} indexed text blocks are protected. Use Original Layout for unsupported objects.")
        coverage.setWordWrap(True)
        layout.addWidget(coverage)
        insert = QPushButton("Insert picture…")
        insert.clicked.connect(self.choose_picture)
        layout.addWidget(insert)
        self.editor = QTextEdit()
        self.editor.setAccessibleName("Continuous tagged paragraph editor")
        self.editor.setAcceptRichText(False)
        self.editor.setStyleSheet("QTextEdit { background: white; color: #18191b; }")
        body = QHBoxLayout()
        layout.addLayout(body, 1)
        body.addWidget(self.editor, 3)
        self.preview = QScrollArea()
        self.preview.setWidgetResizable(True)
        self.preview.setMinimumWidth(290)
        self.preview.setAccessibleName("PDF table preview")
        body.addWidget(self.preview, 2)
        self.preview.hide()
        self.status = QLabel("Text reflows with its source tags. Save a copy to apply changes.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        project = self.buttons.addButton("Save Editing Project…", QDialogButtonBox.ButtonRole.ActionRole)
        project.clicked.connect(self.save_project)
        self.buttons.addButton("Export PDF copy…", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        cursor = self.editor.textCursor()
        start_position = None
        self._formats = {}
        for index, paragraph in enumerate(section.paragraphs, start=1):
            style = default_style(paragraph.source)
            char = QTextCharFormat()
            char.setProperty(_TAG, index)
            char.setFontFamilies([style.family])
            char.setFontPointSize(style.size)
            char.setFontWeight(QFont.Weight.Bold if style.bold else QFont.Weight.Normal)
            char.setFontItalic(style.italic)
            char.setForeground(QColor.fromRgbF(*style.color) if paragraph.marker is not None else QColor("#666b72"))
            block = QTextBlockFormat()
            block.setProperty(_TAG, index)
            block.setBottomMargin(7)
            self._formats[index] = block, char
            if index == 1:
                cursor.setBlockFormat(block)
            else:
                cursor.insertBlock(block, char)
            if start_position is None and paragraph.source.page >= section.page:
                start_position = cursor.position()
            cursor.insertText(paragraph.text, char)
        cursor.setPosition(start_position or 0)
        self.editor.setTextCursor(cursor)
        if draft is not None:
            self.restore_draft(draft)
        self.editor.document().clearUndoRedoStacks()
        self.editor.cursorPositionChanged.connect(self.update_page_label)
        if self.submit is not None:
            self.editor.textChanged.connect(self.schedule_table_preview)
        self.update_page_label()
        self.editor.setFocus()

    def snapshot_draft(self):
        blocks = []
        block = self.editor.document().firstBlock()
        while block.isValid():
            fragments = []
            iterator = block.begin()
            while not iterator.atEnd():
                fragment = iterator.fragment()
                fmt = fragment.charFormat()
                index = fmt.property(_TAG)
                picture = None
                if fmt.isImageFormat():
                    payload, _, _ = self.images[fmt.toImageFormat().name()]
                    picture = base64.b64encode(payload).decode("ascii")
                fragments.append((index, fragment.text() if picture is None else "", picture))
                iterator += 1
            blocks.append((block.blockFormat().property(_TAG), fragments))
            block = block.next()
        return {"blocks": blocks, "cursor": self.editor.textCursor().position()}

    def restore_draft(self, draft):
        self.editor.clear()
        cursor = self.editor.textCursor()
        for position, (index, fragments) in enumerate(draft["blocks"]):
            fmt, char = self._formats[index]
            if position:
                cursor.insertBlock(fmt, char)
            else:
                cursor.setBlockFormat(fmt)
            for tag, text, picture in fragments:
                if picture is None:
                    cursor.insertText(text, self._formats[tag][1])
                else:
                    self.editor.setTextCursor(cursor)
                    self.add_picture(base64.b64decode(picture, validate=True), tag)
                    cursor = self.editor.textCursor()
        cursor.setPosition(max(0, min(draft["cursor"], self.editor.document().characterCount() - 1)))
        self.editor.setTextCursor(cursor)

    def save_project(self):
        from ..edit.tagged_project import SUFFIX, save_project

        output = self.project_path
        if output is None:
            name, _ = QFileDialog.getSaveFileName(self, "Save Editing Project",
                str(self.path.with_suffix(SUFFIX)), "N1cePDF editing projects (*.n1cepdf)")
            if not name:
                return
            output = Path(name).with_suffix(SUFFIX)
        try:
            save_project(output, self.section, self.snapshot_draft())
        except (OSError, EditRefused) as error:
            self.status.setText(str(error))
            return
        self.project_path = output
        self.status.setText(f"Editing project saved · {output.name}")

    def source_index(self):
        cursor = self.editor.textCursor()
        if cursor.atBlockStart():
            return cursor.blockFormat().property(_TAG)
        return cursor.charFormat().property(_TAG) or cursor.blockFormat().property(_TAG)

    def update_page_label(self):
        index = self.source_index()
        if isinstance(index, int) and 1 <= index <= len(self.section.paragraphs):
            paragraph = self.section.paragraphs[index - 1]
            annotation = " · Table cell" if paragraph.cell else " · Protected text" if paragraph.marker is None else ""
            self.page_label.setText(f"Continuous tagged editing · Page {paragraph.source.page + 1}{annotation}")

    def choose_picture(self):
        name, _ = QFileDialog.getOpenFileName(self, "Insert picture", "", "Images (*.png *.jpg *.jpeg *.webp *.bmp)")
        if name:
            try:
                self.add_picture(Path(name).read_bytes())
            except (OSError, EditRefused) as error:
                self.status.setText(str(error))

    def add_picture(self, payload, anchor=None):
        from PIL import Image, ImageOps

        index = self.source_index() if anchor is None else anchor
        if not isinstance(index, int) or self.section.paragraphs[index - 1].marker is None:
            raise EditRefused("Put the cursor in editable text before inserting a picture.")
        try:
            with Image.open(io.BytesIO(payload)) as image:
                if image.width * image.height > 40_000_000:
                    raise EditRefused("This picture exceeds 40 megapixels.")
                image = ImageOps.exif_transpose(image)
                image.thumbnail((1800, 1800))
                data = io.BytesIO()
                image.convert("RGBA").save(data, "PNG")
                width, height = image.size
        except (OSError, Image.DecompressionBombError) as error:
            raise EditRefused("This picture could not be read.") from error
        name = f"picture:{uuid4()}"
        payload = data.getvalue()
        self.images[name] = payload, width, height
        pixmap = QPixmap()
        pixmap.loadFromData(payload)
        self.editor.document().addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), pixmap)
        fmt = QTextImageFormat()
        fmt.setName(name)
        fmt.setProperty(_TAG, index)
        scale = min(1, 180 / width, 100 / height)
        fmt.setWidth(width * scale)
        fmt.setHeight(height * scale)
        cursor = self.editor.textCursor()
        cursor.clearSelection()
        cursor.insertImage(fmt)
        self.editor.setTextCursor(cursor)

    def values(self):
        return self.edits()[0]

    def edits(self):
        paragraphs = [[] for _ in self.section.paragraphs]
        previous = 0
        joins = {}
        pictures = []
        block = self.editor.document().firstBlock()
        while block.isValid():
            segments = {}
            fragment = block.begin()
            while not fragment.atEnd():
                item = fragment.fragment()
                if item.isValid():
                    fmt = item.charFormat()
                    index = fmt.property(_TAG)
                    if not isinstance(index, int) or not 1 <= index <= len(paragraphs) or index < previous:
                        raise EditRefused("The edit changes the order of source tags.")
                    if fmt.isImageFormat():
                        pictures.append((index - 1, self.images[fmt.toImageFormat().name()]))
                    else:
                        segments.setdefault(index, []).append(item.text())
                    previous = index
                fragment += 1
            if not segments and not block.text():
                index = block.blockFormat().property(_TAG)
                if isinstance(index, int) and index >= previous:
                    segments[index] = []
            ids = list(segments)
            if len(ids) > 1:
                for left, right in zip(ids, ids[1:]):
                    if right != left + 1:
                        raise EditRefused("The join crosses intervening tagged content.")
                    joins[left - 1] = right - 1
            for index, text in segments.items():
                paragraphs[index - 1].append("".join(text))
            block = block.next()
        values = tuple("\n".join(parts) for parts in paragraphs)
        groups = []
        for left, right in sorted(joins.items()):
            if groups and groups[-1][-1] == left:
                groups[-1].append(right)
            else:
                groups.append([left, right])
        joined = {i for group in groups for i in group}
        for i, (paragraph, value) in enumerate(zip(self.section.paragraphs, values, strict=True)):
            if paragraph.marker is None and (value != paragraph.text or i in joined):
                raise EditRefused(f"Page {paragraph.source.page + 1}: the edited text is part of a protected layout.")
        return values, tuple(tuple(group) for group in groups), tuple(pictures)

    def schedule_table_preview(self):
        if self._preview_job is not None:
            self._preview_job.cancel()
        self._preview_timer.start()

    def refresh_table_preview(self):
        try:
            values, joins, pictures = self.edits()
        except EditRefused:
            self.preview.hide()
            return
        changed = [p for p, value in zip(self.section.paragraphs, values, strict=True)
                   if p.cell and value != p.text]
        if not changed:
            self.preview.hide()
            return
        current = self.source_index()
        current_page = self.section.paragraphs[current - 1].source.page if isinstance(current, int) else None
        page = next((p.source.page for p in changed if p.source.page == current_page), changed[-1].source.page)

        def render(cancel):
            from ..core.renderer import PageRenderer

            result = write_tagged_section(self.section, values, None, cancel, joins, pictures, preview_page=page)
            if not result or cancel.is_set():
                return ()
            data, start, stop = result
            renderer = PageRenderer(data)
            try:
                return tuple(renderer.render_sync(i, .48) for i in range(start, stop) if not cancel.is_set())
            finally:
                renderer.close()

        def show(result):
            if not result:
                return
            contents = QWidget()
            column = QVBoxLayout(contents)
            for page in result:
                column.addWidget(QLabel(f"PDF preview · Page {page.page + 1}"))
                image = QImage(page.rgb, page.width, page.height, page.width * 3, QImage.Format.Format_RGB888)
                label = QLabel()
                label.setPixmap(QPixmap.fromImage(image))
                column.addWidget(label)
            self.preview.setWidget(contents)
            self.preview.show()
            self.status.setText("Table layout updated. Save a PDF copy to apply changes.")

        def failed(error):
            self.preview.hide()
            self.status.setText(str(error))

        self._preview_job = self.submit(render, show, failed)

    def stop_table_preview(self):
        self._preview_timer.stop()
        if self._preview_job is not None:
            self._preview_job.cancel()
            self._preview_job = None

    def save(self):
        try:
            values, joins, pictures = self.edits()
        except EditRefused as error:
            self.status.setText(str(error))
            return
        suggested = self.path.with_name(f"{self.path.stem}-edited.pdf")
        name, _ = QFileDialog.getSaveFileName(self, "Save tagged PDF copy", str(suggested), "PDF (*.pdf)")
        if not name:
            return
        output = Path(name).with_suffix(".pdf")
        if output.resolve() == self.path.resolve() or (output.exists() and output.samefile(self.path)):
            self.status.setText("Choose a separate PDF file.")
            return
        self.stop_table_preview()
        self.buttons.setEnabled(False)
        self.editor.setReadOnly(True)
        self.status.setText("Reflowing tagged text…")

        def done(result):
            if result:
                self.output = output
                self.accept()

        def failed(error):
            self.editor.setReadOnly(False)
            self.buttons.setEnabled(True)
            self.status.setText(str(error))
            self.editor.setFocus()

        self.submit(lambda cancel: write_tagged_section(self.section, values, output, cancel, joins, pictures), done, failed)

    def reject(self):
        if self.buttons.isEnabled():
            self.stop_table_preview()
            super().reject()
