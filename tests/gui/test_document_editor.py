import threading

from PySide6.QtGui import QFont, QTextCursor
from reportlab.pdfgen.canvas import Canvas

from n1cepdf.core.renderer import PageRenderer
from n1cepdf.ui.document_editor import RichDocumentEditor, export_text_document


def test_continuous_editing_preserves_images_annotations_and_an_unsupported_page(qtbot, tmp_path):
    import pikepdf
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from n1cepdf.edit.document_sections import document_editing_sections

    path = tmp_path / "mixed originals.pdf"
    pdf = Canvas(str(path), pagesize=(400, 500))
    pdf.drawString(30, 420, "Visit this website")
    pdf.linkURL("https://example.test/editor", (30, 417, 126, 434))
    pdf.drawString(30, 375, "First paragraph")
    pdf.drawImage(ImageReader(Image.new("RGB", (12, 10), "blue")), 35, 220, 70, 50)
    pdf.showPage()
    pdf.drawString(30, 430, "Second paragraph with a note")
    pdf.textAnnotation("Keep this note", (215, 412, 232, 432))
    pdf.showPage()
    pdf.circle(120, 280, 80)
    pdf.drawString(30, 430, "Protected page")
    pdf.save()
    data = path.read_bytes()
    renderer = PageRenderer(data)
    try:
        sections, limitations = document_editing_sections(renderer, data, threading.Event())
        assert len(sections) == 1 and len(sections[0].pages) == 2
        assert 2 in limitations
    finally:
        renderer.close()
    editor = RichDocumentEditor(None, path, section=sections[0])
    qtbot.addWidget(editor)
    document = editor.editor.document()
    cursor = document.find("First paragraph")
    cursor.insertText("Updated first paragraph")
    next_page = document.find("Second paragraph")
    next_page.insertText("Updated second paragraph")
    editor.editor.undo()
    assert "Updated second paragraph" not in editor.editor.toPlainText()
    editor.editor.redo()
    output = tmp_path / "mixed exported.pdf"
    export_text_document(document, output, sections[0])
    with pikepdf.open(output) as saved, pikepdf.open(path) as source:
        assert len(saved.pages) == 2
        assert saved.pages[-1].obj.Contents.read_bytes() == source.pages[-1].obj.Contents.read_bytes()
        annots = saved.pages[0].Annots
        assert str(next(a for a in annots if a.Subtype == "/Link").A.URI) == "https://example.test/editor"
        assert str(next(a for a in annots if a.Subtype == "/Text").Contents) == "Keep this note"
    renderer = PageRenderer(output.read_bytes())
    try:
        assert any(obj.kind == "image" for obj in renderer.page_content(0).objects)
        assert "Updated second paragraph" in renderer.page_text(0)
    finally:
        renderer.close()


def test_index_reports_nested_and_reused_form_text_alongside_editable_text(tmp_path):
    path = tmp_path / "forms.pdf"
    pdf = Canvas(str(path))
    pdf.beginForm("nested")
    pdf.drawString(0, 0, "Nested words")
    pdf.endForm()
    pdf.beginForm("outer")
    pdf.translate(4, 5)
    pdf.doForm("nested")
    pdf.endForm()
    pdf.drawString(30, 750, "Editable heading")
    for y in (690, 650):
        pdf.saveState()
        pdf.translate(30, y)
        pdf.doForm("outer")
        pdf.restoreState()
    pdf.save()
    renderer = PageRenderer(path.read_bytes())
    try:
        [(blocks, missing, complex_page)] = renderer.document_text_index(threading.Event())
        assert [block.text.strip() for block in blocks] == ["Editable heading"]
        assert [region.text for region in missing] == ["Nested words", "Nested words"]
        assert all(region.bounds is not None for region in missing)
        assert missing[0].bounds != missing[1].bounds
        assert complex_page
        from n1cepdf.edit.nested_text import replace_form_text
        result = replace_form_text(path.read_bytes(), 0, missing[0], "Edited Țară")
        with_renderer = PageRenderer(result)
        try:
            [(blocks, edited, _)] = with_renderer.document_text_index(threading.Event())
            assert [region.text for region in edited] == ["Edited Țară", "Nested words"]
            assert [block.text.strip() for block in blocks] == ["Editable heading"]
        finally:
            with_renderer.close()
    finally:
        renderer.close()


def test_rich_document_export_is_searchable_and_retains_formatting(qtbot, tmp_path):
    editor = RichDocumentEditor(None, None, [])
    qtbot.addWidget(editor)
    editor.editor.insertPlainText("Romania\nSecond paragraph")
    cursor = editor.editor.textCursor()
    cursor.movePosition(QTextCursor.MoveOperation.Start)
    cursor.movePosition(QTextCursor.MoveOperation.EndOfWord, QTextCursor.MoveMode.KeepAnchor)
    editor.editor.setTextCursor(cursor)
    editor._format(lambda fmt: fmt.setFontWeight(QFont.Weight.Bold))
    path = tmp_path / "edited.pdf"
    export_text_document(editor.editor.document(), path)
    renderer = PageRenderer(path.read_bytes())
    try:
        assert "Romania" in renderer.page_text(0)
        assert "Second paragraph" in renderer.page_text(0)
        assert any("bold" in run.font_name.lower() and "Romania" in run.text
                   for run in renderer.page_content(0).runs)
    finally:
        renderer.close()


def test_reconstruction_keeps_mixed_style_fragments_on_one_line(qtbot, tmp_path):
    path = tmp_path / "style.pdf"
    pdf = Canvas(str(path))
    pdf.setFont("Helvetica", 12)
    pdf.drawString(35, 745, "Plain")
    pdf.setFont("Helvetica-Bold", 12)
    pdf.drawString(64, 745, "bold")
    pdf.save()
    renderer = PageRenderer(path.read_bytes())
    try:
        editor = RichDocumentEditor(None, path, renderer.document_text_index(threading.Event()))
        qtbot.addWidget(editor)
        assert editor.editor.toPlainText() == "Plain bold"
        block = editor.editor.document().firstBlock()
        assert not block.next().isValid()
        it = block.begin()
        assert it.fragment().charFormat().fontWeight() < QFont.Weight.Bold
        it += 1
        assert it.fragment().charFormat().fontWeight() >= QFont.Weight.Bold
    finally:
        renderer.close()


def test_ruled_table_reconstructs_editable_cells(qtbot, tmp_path):
    path = tmp_path / "ledger.pdf"
    pdf = Canvas(str(path))
    for x in (40, 160, 290):
        pdf.line(x, 600, x, 680)
    for y in (600, 640, 680):
        pdf.line(40, y, 290, y)
    for x, y, value in ((50, 655, "Name"), (170, 655, "Amount"), (50, 615, "Paper"), (170, 615, "42")):
        pdf.drawString(x, y, value)
    pdf.save()
    renderer = PageRenderer(path.read_bytes())
    try:
        editor = RichDocumentEditor(None, path, renderer.document_text_index(threading.Event()))
        qtbot.addWidget(editor)
        cursor = editor.editor.document().find("42")
        assert cursor.currentTable().rows() == 2
        assert cursor.currentTable().columns() == 2
        cursor.insertText("56")
        saved = tmp_path / "edited ledger.pdf"
        export_text_document(editor.editor.document(), saved)
        reopened = PageRenderer(saved.read_bytes())
        try:
            text = reopened.page_text(0)
            assert all(value in text for value in ("Name", "Amount", "Paper", "56"))
            assert "42" not in text
            second_editor = RichDocumentEditor(None, saved, reopened.document_text_index(threading.Event()))
            qtbot.addWidget(second_editor)
            assert second_editor.editor.document().find("56").currentTable().columns() == 2
        finally:
            reopened.close()
    finally:
        renderer.close()


def test_borderless_table_recovers_repeated_columns_and_round_trips(qtbot, tmp_path):
    path = tmp_path / "borderless.pdf"
    pdf = Canvas(str(path))
    for y, values in ((700, ("Item", "Count")), (680, ("Paper", "42")), (660, ("Ink", "56"))):
        for x, value in zip((40, 200), values):
            pdf.drawString(x, y, value)
    pdf.save()
    renderer = PageRenderer(path.read_bytes())
    try:
        editor = RichDocumentEditor(None, path, renderer.document_text_index(threading.Event()))
        qtbot.addWidget(editor)
        cell = editor.editor.document().find("56")
        assert cell.currentTable().rows() == 3
        cell.insertText("58")
        output = tmp_path / "updated borderless.pdf"
        export_text_document(editor.editor.document(), output)
    finally:
        renderer.close()
    reopened = PageRenderer(output.read_bytes())
    try:
        second = RichDocumentEditor(None, output, reopened.document_text_index(threading.Event()))
        qtbot.addWidget(second)
        assert second.editor.document().find("58").currentTable().columns() == 2
    finally:
        reopened.close()


def test_merged_header_and_vertical_cell_round_trip(qtbot, tmp_path):
    path = tmp_path / "merged.pdf"
    pdf = Canvas(str(path))
    for y in (600, 680, 720):
        pdf.line(40, y, 300, y)
    pdf.line(160, 640, 300, 640)
    pdf.line(40, 600, 40, 720)
    pdf.line(300, 600, 300, 720)
    pdf.line(160, 600, 160, 680)
    for x, y, value in ((90, 698, "Merged heading"), (50, 638, "Full height"), (170, 658, "Top"),
                        (170, 618, "Bottom")):
        pdf.drawString(x, y, value)
    pdf.save()
    renderer = PageRenderer(path.read_bytes())
    try:
        editor = RichDocumentEditor(None, path, renderer.document_text_index(threading.Event()))
        qtbot.addWidget(editor)
        table = editor.editor.document().find("Merged heading").currentTable()
        assert table.cellAt(0, 0).columnSpan() == 2
        assert table.cellAt(1, 0).rowSpan() == 2
        output = tmp_path / "merged saved.pdf"
        export_text_document(editor.editor.document(), output)
    finally:
        renderer.close()
    reopened = PageRenderer(output.read_bytes())
    try:
        second = RichDocumentEditor(None, output, reopened.document_text_index(threading.Event()))
        qtbot.addWidget(second)
        table = second.editor.document().find("Merged heading").currentTable()
        assert table.cellAt(0, 0).columnSpan() == 2
        assert table.cellAt(1, 0).rowSpan() == 2
    finally:
        reopened.close()


def test_nested_kerning_array_can_be_replaced(qtbot, tmp_path):
    import io
    import pikepdf
    from n1cepdf.edit.nested_text import replace_form_text

    path = tmp_path / "kerning.pdf"
    c = Canvas(str(path))
    c.beginForm("pair")
    c.addLiteral("BT /F1 12 Tf 1 0 0 1 5 20 Tm [(Hel) -10 (lo)] TJ ET")
    c.endForm()
    c.doForm("pair")
    c.save()
    stream = io.BytesIO()
    with pikepdf.open(path) as pdf:
        page = pdf.pages[0]
        form = next(iter(page.Resources.XObject.values()))
        form.Resources.Font = page.Resources.Font
        pdf.save(stream)
    data = stream.getvalue()
    renderer = PageRenderer(data)
    try:
        _, regions, _ = renderer.document_text_index(threading.Event())[0]
        assert [r.text for r in regions] == ["Hello"]
        result = replace_form_text(data, 0, regions[0], "World")
    finally:
        renderer.close()
    reopened = PageRenderer(result)
    try:
        assert "World" in reopened.page_text(0)
    finally:
        reopened.close()
