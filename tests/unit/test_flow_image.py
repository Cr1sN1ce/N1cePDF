import io

import pytest
from PIL import Image, ImageDraw
from reportlab.pdfgen.canvas import Canvas

from n1cepdf.core.document import PdfDocument
from n1cepdf.core.file_manager import save_atomic
from n1cepdf.edit.flow_image import plan_image_layout
from n1cepdf.edit.objects import ImageBox
from n1cepdf.edit.session import EditSession


def test_image_stacking_and_text_clearance_survive_reopen(tmp_path):
    path = tmp_path / "image layout.pdf"
    pdf = Canvas(str(path), pagesize=(360, 480))
    pdf.setFont("Helvetica", 12)
    pdf.drawString(35, 400, "Heading")
    pdf.drawString(35, 310, "Text by the image")
    pdf.drawString(35, 30, "Text near the bottom")
    pdf.showPage()
    pdf.drawString(35, 420, "Original second page")
    pdf.save()
    buffer = io.BytesIO()
    Image.new("RGB", (32, 20), "red").save(buffer, "PNG")
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        image = ImageBox(key, 35, 260, 135, 335, buffer.getvalue())
        session.add_object(image)
        session.commit(plan_image_layout(session, 0, key, image, "behind"))
        content = session.inspect_page(0)
        assert [obj.kind for obj in content.objects] == ["image", "text", "text", "text"]
        session.commit(plan_image_layout(session, 0, key, content.objects[0], "above"))
        content = session.inspect_page(0)
        assert [obj.kind for obj in content.objects] == ["text", "text", "text", "image"]
        session.commit(plan_image_layout(session, 0, key, content.objects[-1], "block"))
        assert doc.page_count == 3
        current = session.inspect_page(0)
        moved = next(r for r in current.runs if r.text.strip() == "Text by the image")
        assert moved.bbox[3] <= 252
        assert any(r.text.strip() == "Text near the bottom" for r in session.inspect_page(1).runs)
        assert session.undo() and doc.page_count == 2
        assert session.redo() and doc.page_count == 3

        output = tmp_path / "image layout saved.pdf"
        save_atomic(doc, output, session=session)
    finally:
        doc.close()
    reopened = PdfDocument.open(output)
    try:
        session = EditSession(reopened)
        assert reopened.page_count == 3
        assert sum(obj.kind == "image" for obj in session.inspect_page(0).objects) == 1
        assert "Text near the bottom" in session.inspect_page(1).runs[0].text
        assert "Original second page" in session.inspect_page(2).runs[0].text
    finally:
        reopened.close()


def test_square_wrap_preserves_words_and_reserves_the_image_rectangle(tmp_path):
    path = tmp_path / "square.pdf"
    pdf = Canvas(str(path), pagesize=(360, 480))
    pdf.setFont("Helvetica", 12)
    rows = (
        "The first line has words that should wrap",
        "around the image with all of the text kept",
        "and the final few words remain here.",
    )
    for row, y in zip(rows, (400, 385, 370)):
        pdf.drawString(35, y, row)
    pdf.drawString(35, 315, "Following paragraph")
    pdf.save()
    buffer = io.BytesIO()
    Image.new("RGB", (30, 20), "blue").save(buffer, "PNG")
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        before = session.inspect_page(0)
        assert any(len(block.lines) == 3 for block in before.blocks)
        image = ImageBox(key, 35, 352, 171, 410, buffer.getvalue())
        session.add_object(image)
        session.commit(plan_image_layout(session, 0, key, image, "square"))
        content = session.inspect_page(0)
        wrapped = sorted((r for r in content.runs if r.text.strip() != "Following paragraph"),
                         key=lambda r: -r.baseline[1])
        assert " ".join(" ".join(r.text.split()) for r in wrapped) == " ".join(rows)
        beside = [r for r in wrapped if r.bbox[3] > 352]
        assert beside and all(r.baseline[0] >= 179 for r in beside)
        assert any(r.bbox[0] < 40 for r in wrapped if r.bbox[3] < 352)
    finally:
        doc.close()


@pytest.mark.parametrize("mode", ["tight", "through"])
def test_transparent_image_wrap_uses_outer_contour_or_inner_gaps(tmp_path, mode):
    path = tmp_path / "contour.pdf"
    pdf = Canvas(str(path), pagesize=(360, 480))
    pdf.setFont("Helvetica", 12)
    text = "One two three four five six seven eight nine ten eleven twelve."
    pdf.drawString(35, 400, text)
    pdf.save()
    transparent = Image.new("RGBA", (120, 60))
    paint = ImageDraw.Draw(transparent)
    paint.rectangle((18, 0, 29, 59), fill="red")
    paint.rectangle((82, 0, 93, 59), fill="red")
    buffer = io.BytesIO()
    transparent.save(buffer, "PNG")
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        image = ImageBox(key, 35, 345, 275, 410, buffer.getvalue())
        session.add_object(image)
        session.commit(plan_image_layout(session, 0, key, image, mode))
        rows = sorted(session.inspect_page(0).runs, key=lambda r: (-r.baseline[1], r.baseline[0]))
        assert " ".join(" ".join(row.text.split()) for row in rows) == text
        first = [r for r in rows if abs(r.baseline[1] - 400) < .01]
        if mode == "tight":
            assert len(first) == 1 and 220 < first[0].baseline[0] < 250
        else:
            assert len(first) >= 2 and first[0].baseline[0] == pytest.approx(35)
            assert any(95 < r.baseline[0] < 120 for r in first[1:])
    finally:
        doc.close()
