from pathlib import Path

import pytest
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from n1cepdf.core.document import PdfDocument
from n1cepdf.core.file_manager import save_atomic
from n1cepdf.edit.session import EditSession


@pytest.fixture
def positioned(tmp_path):
    path = tmp_path / "positioned.pdf"
    c = canvas.Canvas(str(path))
    c.setFont("Helvetica", 12)
    c.setFillColorRGB(.2, .4, .6)

    def show(value, x, y):
        for ch in value:
            if ch != " ":
                c.drawString(x, y, ch)
            x += stringWidth(ch, "Helvetica", 12)

    show("O prima linie din paragraf", 50, 740)
    show("a doua linie.", 50, 725)
    show("Coloana din dreapta", 290, 740)
    show("Ultimul rand.", 290, 725)
    show("Alt paragraf", 50, 695)
    show("Data 26.11.2026", 50, 650)
    c.line(150, 620, 150, 642)
    show("Nume", 115, 630)
    show("Valoare", 152, 630)
    c.save()
    return path


def test_positioned_glyphs_form_lines_and_paragraphs_without_crossing_cells(positioned: Path):
    doc = PdfDocument.open(positioned)
    try:
        content = EditSession(doc).inspect_page(0)
        lines = {run.text: run for run in content.runs}
        assert set(lines) == {
            "O prima linie din paragraf", "a doua linie.", "Coloana din dreapta",
            "Ultimul rand.", "Alt paragraf", "Data 26.11.2026", "Nume", "Valoare",
        }
        assert len(lines["Data 26.11.2026"].targets) == len("Data26.11.2026")
        blocks = [b for b in content.blocks if b.lines]
        assert {b.text for b in blocks} == {
            "O prima linie din paragraf\na doua linie.", "Coloana din dreapta\nUltimul rand.",
        }
    finally:
        doc.close()


def test_grouped_replacement_round_trip_unicode_undo_and_delete(positioned, tmp_path):
    doc = PdfDocument.open(positioned)
    session = EditSession(doc)
    key = doc.page_key(0)
    before = session.inspect_page(0)
    paragraph = next(b for b in before.blocks if b.text.startswith("O prima"))
    old_first, old_second = paragraph.lines
    value = "Țară, ăâîșț"
    session.commit(session.plan_text_edit(key, paragraph, value + "\n" + old_second.text))
    assert session.undo()
    assert session.inspect_page(0) == before
    assert session.redo()
    result = tmp_path / "edited.pdf"
    save_atomic(doc, result, session=session)
    doc.close()

    reopened = PdfDocument.open(result)
    try:
        session = EditSession(reopened)
        content = session.inspect_page(0)
        lines = {line.text: line for line in content.runs}
        assert old_first.text not in lines
        assert lines[value].baseline == pytest.approx(old_first.baseline)
        assert lines[value].font_size == pytest.approx(old_first.font_size)
        assert lines[value].color == old_first.color
        assert lines[old_second.text].bbox == old_second.bbox
        assert len([obj for obj in content.objects if obj.kind == "path"]) == 1
        assert all(obj.kind != "image" for obj in content.objects)
        key = reopened.page_key(0)
        cell = lines["Nume"]
        session.commit(session.plan_text_edit(key, cell, ""))
        assert {line.text for line in session.inspect_page(0).runs} == set(lines) - {"Nume"}
        new_value = "Text reeditat: șț"
        updated = next(line for line in session.inspect_page(0).runs if line.text == value)
        session.commit(session.plan_text_edit(key, updated, new_value))
        assert new_value in {line.text for line in session.inspect_page(0).runs}
    finally:
        reopened.close()


def test_positioned_text_preserves_transformed_font_metrics(tmp_path):
    path = tmp_path / "scaled.pdf"
    c = canvas.Canvas(str(path))
    c.translate(40, 680)
    c.scale(.75, .75)
    x = 0
    for ch in "Scala":
        obj = c.beginText(x, 0)
        obj.setFont("Helvetica", 16)
        obj.setHorizScale(70)
        obj.setCharSpace(1)
        obj.textOut(ch)
        c.drawText(obj)
        x += .7 * (stringWidth(ch, "Helvetica", 16) + 1)
    c.save()
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        run, = session.inspect_page(0).runs
        assert run.text == "Scala"
        session.commit(session.plan_text_edit(doc.page_key(0), run, "Nou"))
        edited, = session.inspect_page(0).runs
        assert edited.font_size == pytest.approx(12)
        assert edited.matrix_scale[0] / edited.matrix_scale[1] == pytest.approx(.7)
        assert edited.char_spacing == pytest.approx(.75)
        assert edited.baseline == run.baseline
    finally:
        doc.close()
