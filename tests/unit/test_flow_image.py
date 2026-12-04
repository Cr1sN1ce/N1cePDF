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


def test_square_wrap_moves_two_paragraphs_in_one_undo_step(tmp_path):
    path = tmp_path / "two paragraphs.pdf"
    pdf = Canvas(str(path), pagesize=(400, 520))
    pdf.setFont("Helvetica", 12)
    pdf.drawString(35, 430, "First paragraph with a few words.")
    pdf.drawString(35, 380, "Second paragraph with a few words.")
    pdf.drawString(35, 280, "Outside the image")
    pdf.save()
    buffer = io.BytesIO()
    Image.new("RGB", (30, 20), "blue").save(buffer, "PNG")
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        image = ImageBox(key, 34, 340, 135, 450, buffer.getvalue())
        session.add_object(image)
        session.commit(plan_image_layout(session, 0, key, image, "square"))
        changed = session.inspect_page(0)
        assert all(next(r for r in changed.runs if r.text.startswith(prefix)).baseline[0] >= 143
                   for prefix in ("First paragraph", "Second paragraph"))
        assert session.undo()
        original = session.inspect_page(0)
        assert original.runs[0].baseline[0] == pytest.approx(35)
        assert session.layer.get(image.id) == image
    finally:
        doc.close()


def test_image_wrap_reapplies_on_move_after_save(tmp_path):
    path = tmp_path / "image anchor.pdf"
    pdf = Canvas(str(path), pagesize=(400, 520))
    pdf.drawString(35, 400, "Paragraph beside the new position")
    pdf.save()
    buffer = io.BytesIO()
    Image.new("RGB", (30, 20), "blue").save(buffer, "PNG")
    first = PdfDocument.open(path)
    saved = tmp_path / "anchored.pdf"
    try:
        session = EditSession(first)
        key = first.page_key(0)
        image = ImageBox(key, 35, 200, 105, 250, buffer.getvalue())
        session.add_object(image)
        session.commit(plan_image_layout(session, 0, key, image, "square"))
        save_atomic(first, saved, session=session)
    finally:
        first.close()
    doc = PdfDocument.open(saved)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        info = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
        plan = session.plan_image_edit(key, 0, info, (35, 365, 105, 415))
        session.commit(plan)
        assert session.inspect_page(0).runs[0].baseline[0] >= 113
        moved = next(o for o in session.inspect_page(0).objects if o.kind == "image")
        session.commit(session.plan_image_edit(key, 0, moved, (35, 210, 105, 260)))
        restored = session.inspect_page(0).runs[0]
        assert restored.text.strip() == "Paragraph beside the new position"
        assert restored.baseline == pytest.approx((35, 400))
        assert session.undo()
        assert session.inspect_page(0).runs[0].baseline[0] >= 113
        assert session.undo()
        assert session.inspect_page(0).runs[0].baseline[0] == pytest.approx(35)
    finally:
        doc.close()


def test_restore_continuation_text_links_and_notes_after_reopen(tmp_path):
    import pikepdf

    path = tmp_path / "annotated source.pdf"
    pdf = Canvas(str(path), pagesize=(360, 480))
    pdf.drawString(35, 440, "Heading")
    pdf.drawString(35, 325, "Text by the image")
    pdf.drawString(35, 30, "Linked text near the bottom")
    pdf.linkURL("https://example.test/continue", (35, 27, 180, 42))
    pdf.textAnnotation("Review", (190, 26, 208, 43))
    pdf.highlightAnnotation("Marked", (35, 27, 180, 42))
    pdf.showPage()
    pdf.drawString(35, 420, "Original successor")
    pdf.save()
    with pikepdf.open(path) as original:
        expected = [tuple(map(float, item.Rect)) for item in original.pages[0].Annots]
    buffer = io.BytesIO()
    Image.new("RGB", (32, 20), "red").save(buffer, "PNG")
    wrapped = tmp_path / "wrapped with annotations.pdf"
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        image = ImageBox(key, 35, 250, 135, 348, buffer.getvalue())
        session.add_object(image)
        session.commit(plan_image_layout(session, 0, key, image, "block"))
        assert doc.page_count == 3
        assert len(doc.pdf.pages[1].Annots) == 3
        save_atomic(doc, wrapped, session=session)
    finally:
        doc.close()

    doc = PdfDocument.open(wrapped)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        image = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
        session.commit(session.plan_image_edit(key, 0, image, (200, 365, 300, 415)))
        assert doc.page_count == 2
        assert any(row.text.strip() == "Linked text near the bottom" and row.baseline == pytest.approx((35, 30))
                   for row in session.inspect_page(0).runs)
        assert "Original successor" in session.inspect_page(1).runs[0].text
        annots = list(doc.pdf.pages[0].Annots)
        assert len(annots) == len(expected)
        assert all(tuple(map(float, obj.Rect)) == pytest.approx(rect) for obj, rect in zip(annots, expected))
        assert str(annots[0].A.URI) == "https://example.test/continue"
        assert str(annots[1].Contents) == "Review"
        assert str(annots[2].Subtype) == "/Highlight"
        expected_quads = (35, 27, 180, 27, 35, 42, 180, 42)
        assert tuple(map(float, annots[2].QuadPoints)) == pytest.approx(expected_quads)
        assert session.undo() and doc.page_count == 3
        assert len(doc.pdf.pages[1].Annots) == 3
        assert session.redo() and doc.page_count == 2
        final = tmp_path / "restored with annotations.pdf"
        save_atomic(doc, final, session=session)
        with pikepdf.open(final) as saved:
            assert len(saved.pages) == 2
            assert all(tuple(map(float, obj.Rect)) == pytest.approx(rect)
                       for obj, rect in zip(saved.pages[0].Annots, expected, strict=True))
    finally:
        doc.close()


@pytest.mark.parametrize("mode", ["square", "tight", "through"])
def test_side_wrap_restores_split_links_and_highlights(mode, tmp_path):
    import pikepdf

    path = tmp_path / "side source.pdf"
    pdf = Canvas(str(path), pagesize=(360, 480))
    value = "One two three four five six seven eight nine ten eleven twelve"
    pdf.drawString(35, 65, value)
    pdf.linkURL("https://example.test/side", (35, 62, 346, 78))
    pdf.highlightAnnotation("Marked text", (35, 62, 346, 78))
    pdf.textAnnotation("Separate note", (35, 14, 50, 27))
    pdf.showPage()
    pdf.drawString(35, 440, "Existing second page")
    pdf.save()
    image = io.BytesIO()
    Image.new("RGB", (20, 20), "blue").save(image, "PNG")
    wrapped = tmp_path / "side wrapped.pdf"
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        box = ImageBox(key, 30, 15, 258, 90, image.getvalue())
        session.add_object(box)
        session.commit(plan_image_layout(session, 0, key, box, mode))
        assert doc.page_count > 2
        assert any(annot.Subtype == "/Link" for annot in doc.pdf.pages[1].Annots)
        save_atomic(doc, wrapped, session=session)
    finally:
        doc.close()
    doc = PdfDocument.open(wrapped)
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        box = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
        session.commit(session.plan_image_edit(key, 0, box, (110, 220, 338, 295)))
        assert doc.page_count == 2
        restored = next(run for run in session.inspect_page(0).runs if run.text.strip() == value)
        assert restored.baseline == pytest.approx((35, 65))
        assert session.inspect_page(1).runs[0].text.strip() == "Existing second page"
        link, highlight, note = doc.pdf.pages[0].Annots
        assert str(link.A.URI) == "https://example.test/side"
        assert str(note.Contents) == "Separate note"
        with pikepdf.open(path) as original:
            assert list(highlight.QuadPoints) == list(original.pages[0].Annots[1].QuadPoints)
            assert all(tuple(map(float, a.Rect)) == pytest.approx(tuple(map(float, b.Rect)))
                       for a, b in zip(doc.pdf.pages[0].Annots, original.pages[0].Annots, strict=True))
        assert session.undo() and doc.page_count > 2
        assert session.redo() and doc.page_count == 2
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
