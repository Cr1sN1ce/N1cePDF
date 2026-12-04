from pathlib import Path
import io

import pikepdf

import pytest
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from n1cepdf.core.document import PdfDocument
from n1cepdf.core.file_manager import save_atomic
from n1cepdf.edit.flow_text import ReflowSwap, prepare_flow
from n1cepdf.edit.objects import Comment, ImageBox, Ink, Markup
from n1cepdf.edit.pdfium_edit import EditRefused
from n1cepdf.edit.writer import apply_layer
from n1cepdf.edit.session import EditSession


def flow_fixture(path: Path, *, link=True, same_size=False):
    c = canvas.Canvas(str(path), pagesize=(360, 480))
    c.setFont("Helvetica", 12)
    c.drawString(35, 445, "Heading stays")
    c.drawString(35, 400, "First line of the paragraph")
    c.drawString(35, 385, "second line")
    c.drawString(35, 330, "Next paragraph")
    if link:
        c.linkURL("https://example.test", (35, 328, 125, 343))
    c.drawString(185, 330, "Table entry")
    c.rect(35, 260, 80, 35)
    c.drawImage(ImageReader(Image.new("RGB", (12, 12), "red")), 125, 260, 35, 35)
    c.showPage()
    if not same_size:
        c.setPageSize((370, 490))
    c.drawString(35, 430, "Second page stays")
    c.save()
    return path


def annotation_fixture(path):
    flow_fixture(path)
    with pikepdf.open(io.BytesIO(path.read_bytes())) as pdf:
        page = pdf.pages[0]
        link = page.obj.Annots[0]
        link.P = page.obj
        link.QuadPoints = [35, 343, 125, 343, 35, 328, 125, 328]
        # This destination must continue pointing at the original second page.
        del link["/A"]
        link.Dest = pikepdf.Array([pdf.pages[1].obj, pikepdf.Name.Fit])
        key = page.obj.objgen
        apply_layer(pdf, {0: [
            Markup(key, "highlight", ((37, 330, 116, 341),), color=(1, 1, 0)),
            Ink(key, (((152, 276), (170, 280)),)),
            Comment(key, 184, 300, "Review this part", "Reviewer"),
        ]})
        note = page.obj.Annots[-1]
        popup = pdf.make_indirect(pikepdf.Dictionary(
            Subtype=pikepdf.Name.Popup, Rect=[203, 247, 315, 292], Parent=note, P=page.obj))
        note.Popup = popup
        page.obj.Annots.append(popup)
        pdf.save(path)
    return path


def test_reflow_moves_text_and_graphics_and_round_trips(tmp_path):
    with_path = flow_fixture(tmp_path / "flow.pdf")
    doc = PdfDocument.open(with_path)
    try:
        session = EditSession(doc)
        before = session.inspect_page(0)
        block = next(b for b in before.blocks if b.text.startswith("First line"))
        page = prepare_flow(doc.snapshot_bytes(), block, doc.page_crop_box(0), 0)
        assert len(page.lines) == 2
        assert "First line of the paragraph second line" == page.text
        result = page.build("Țară nouă\na doua linie\na treia linie", session.catalog)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        after = session.inspect_page(0)
        for value in ("Next paragraph", "Table entry"):
            assert next(r.baseline[1] for r in after.runs if r.text.strip() == value) == pytest.approx(315)
        assert next(r.baseline[1] for r in after.runs if r.text == "Heading stays") == pytest.approx(445)
        for kind in ("path", "image"):
            old = next(o.bbox for o in before.objects if o.kind == kind)
            new = next(o.bbox for o in after.objects if o.kind == kind)
            assert new == pytest.approx((old[0], old[1] - 15, old[2], old[3] - 15))
        assert list(doc.pdf.pages[0].obj.Annots[0].Rect) == [35, 313, 125, 328]
        assert session.undo()
        assert list(doc.pdf.pages[0].obj.Annots[0].Rect) == [35, 328, 125, 343]
        assert session.inspect_page(0) == before
        assert session.redo()
        output = tmp_path / "saved.pdf"
        save_atomic(doc, output, session=session)
        reopened = PdfDocument.open(output)
        try:
            saved = EditSession(reopened)
            assert "Țară nouă" in {r.text for r in saved.inspect_page(0).runs}
            assert [r.text for r in saved.inspect_page(1).runs] == ["Second page stays"]
        finally:
            reopened.close()
    finally:
        doc.close()


def test_reflow_moves_all_fragments_of_tightly_spaced_next_line(tmp_path):
    path = tmp_path / "tight-lines.pdf"
    c = canvas.Canvas(str(path), pagesize=(360, 480))
    c.setFont("Helvetica", 12)
    c.drawString(35, 400, "Editing glyphs")
    c.drawString(35, 392, "NEXT")
    c.drawString(70, 392, "line")
    c.save()
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        before = session.inspect_page(0)
        line = next(r for r in before.runs if r.text.strip() == "Editing glyphs")
        following = next(r for r in before.runs if r.text == "NEXT line")
        assert following.bbox[3] > line.bbox[1]
        draft = prepare_flow(doc.snapshot_bytes(), line, doc.page_crop_box(0), 0)
        assert {o.index for o in draft.downstream} == {i for i, _, _ in following.targets}
        value = "Editing glyphs\nInserted row"
        result = draft.build(value, session.catalog)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        after = session.inspect_page(0).runs
        moved_line = next(r for r in after if r.text == following.text)
        inserted = next(r for r in after if r.text.strip() == "Inserted row")
        assert moved_line.baseline[1] < following.baseline[1]
        assert moved_line.bbox[3] < inserted.bbox[1]
    finally:
        doc.close()


def test_reflow_moves_pending_image_and_keeps_it_editable_after_save(tmp_path):
    doc = PdfDocument.open(flow_fixture(tmp_path / "pending-image.pdf"))
    try:
        session = EditSession(doc)
        key = doc.page_key(0)
        buffer = io.BytesIO()
        Image.new("RGB", (12, 12), "blue").save(buffer, "PNG")
        image = ImageBox(key, 190, 235, 220, 265, buffer.getvalue())
        session.add_object(image)
        block = next(b for b in session.inspect_page(0).blocks if b.text.startswith("First line"))
        draft = prepare_flow(doc.snapshot_bytes(), block, doc.page_crop_box(0), 0, (image,))
        value = "First line\nSecond line\nThird line"
        preview = draft.build(value, session.catalog, preview=True)
        with pikepdf.open(io.BytesIO(preview.data)) as pdf:
            assert sum(str(o.get("/Subtype", "")) == "/Image" for o in pdf.pages[0].Resources.XObject.values()) == 2
        session.push(ReflowSwap(session, key, draft.build(value, session.catalog)))
        expected = (190, 220, 220, 250)
        moved_image = session.layer.get(image.id)
        assert (moved_image.x0, moved_image.y0, moved_image.x1, moved_image.y1) == expected
        output = tmp_path / "saved-image.pdf"
        save_atomic(doc, output, session=session)
        reopened = PdfDocument.open(output)
        try:
            assert any(o.kind == "image" and o.bbox == pytest.approx(expected)
                       for o in EditSession(reopened).inspect_page(0).objects)
        finally:
            reopened.close()
    finally:
        doc.close()


def test_reflow_wraps_with_annotation_overflow(tmp_path):
    doc = PdfDocument.open(flow_fixture(tmp_path / "overflow.pdf"))
    try:
        session = EditSession(doc)
        block = next(b for b in session.inspect_page(0).blocks if b.text.startswith("First line"))
        page = prepare_flow(doc.snapshot_bytes(), block, doc.page_crop_box(0), 0)
        _, lines, delta, _ = page.layout("word " * 38, session.catalog)
        assert len(lines) > 2 and delta < 0
        _, lines, delta, _ = page.layout("Short.", session.catalog)
        assert len(lines) == 1 and delta == pytest.approx(15)
        result = page.build("Long line\n" * 40, session.catalog)
        assert result.annotations[0].page_offset == 1
        assert session.inspect_page(0).blocks[1] == block
    finally:
        doc.close()



def test_reflow_stays_inside_a_confirmed_column(tmp_path):
    path = tmp_path / "confirmed columns.pdf"
    c = canvas.Canvas(str(path), pagesize=(400, 480))
    for value, x, y in (("Left column", 35, 400), ("Right column", 225, 400),
                        ("Left continuation", 35, 355), ("Right continuation", 225, 355)):
        c.drawString(x, y, value)
    c.save()
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        before = session.inspect_page(0)
        line = next(r for r in before.runs if r.text.strip() == "Left column")
        draft = prepare_flow(doc.snapshot_bytes(), line, doc.page_crop_box(0), 0)
        result = draft.build("Changed left column\nAnother line", session.catalog)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        after = session.inspect_page(0)
        for original in (r for r in before.runs if r.text.startswith("Right")):
            current = next(r for r in after.runs if r.text.strip() == original.text.strip())
            assert current.bbox == pytest.approx(original.bbox)
        assert next(r for r in after.runs if r.text.startswith("Left continuation")).baseline[1] < 355
    finally:
        doc.close()


def test_reflow_protects_neighboring_column(tmp_path):
    path = tmp_path / "columns.pdf"
    c = canvas.Canvas(str(path), pagesize=(360, 480))
    c.drawString(35, 400, "Left column")
    c.drawString(210, 400, "Right column")
    c.save()
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        left = next(r for r in session.inspect_page(0).runs if r.text.strip() == "Left column")
        with pytest.raises(EditRefused, match="shares its area"):
            prepare_flow(doc.snapshot_bytes(), left, doc.page_crop_box(0), 0)
    finally:
        doc.close()



def test_overflow_moves_text_and_objects_to_continuation(tmp_path):
    doc = PdfDocument.open(flow_fixture(tmp_path / "long.pdf", link=False))
    try:
        session = EditSession(doc)
        before = session.inspect_page(0)
        run = next(b for b in before.blocks if b.text.startswith("First line"))
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        text = "\n".join(f"Line {i:02d}" for i in range(29))
        result = draft.build(text, session.catalog)
        key = doc.page_key(1)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        assert doc.page_count == 3 and doc.page_key(2) == key
        assert "Line 28" in {r.text.strip() for r in session.inspect_page(1).runs}
        assert "Next paragraph" in {r.text.strip() for r in session.inspect_page(1).runs}
        for kind in ("path", "image"):
            assert not any(o.kind == kind for o in session.inspect_page(0).objects)
            assert sum(o.kind == kind for o in session.inspect_page(1).objects) == 1
        assert session.undo() and doc.page_count == 2 and session.inspect_page(0) == before
        assert session.redo() and doc.page_count == 3
    finally:
        doc.close()



def test_annotations_follow_text_with_original_destinations_and_undo(tmp_path):
    doc = PdfDocument.open(annotation_fixture(tmp_path / "annotations.pdf"))
    try:
        session = EditSession(doc)
        run = next(r for r in session.inspect_page(0).blocks if r.text.startswith("First line"))
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        text = "\n".join(f"Line {i:02d}" for i in range(29))
        preview = draft.build(text, session.catalog, preview=True)
        result = draft.build(text, session.catalog)
        source_annots = doc.pdf.pages[0].obj.Annots
        originals = {str(a.Subtype): a for a in source_annots}
        before = {kind: list(a.Rect) for kind, a in originals.items()}
        with pikepdf.open(io.BytesIO(preview.data)) as pdf:
            expected = {str(a.Subtype): list(a.Rect) for a in pdf.pages[1].obj.Annots}
            assert set(expected) == {"/Link", "/Highlight", "/Ink", "/Text", "/Popup"}
            assert not len(pdf.pages[0].obj.Annots)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        assert not len(doc.pdf.pages[0].obj.Annots)
        moved = {str(a.Subtype): a for a in doc.pdf.pages[1].obj.Annots}
        assert {kind: list(a.Rect) for kind, a in moved.items()} == expected
        assert all(moved[kind].objgen == old.objgen for kind, old in originals.items())
        assert moved["/Link"].Dest[0].objgen == doc.pdf.pages[2].obj.objgen
        assert moved["/Popup"].Parent.objgen == moved["/Text"].objgen
        assert moved["/Text"].Popup.objgen == moved["/Popup"].objgen
        assert all(a.P.objgen == doc.pdf.pages[1].obj.objgen for a in moved.values())
        for kind in ("/Link", "/Highlight"):
            assert float(moved[kind].QuadPoints[1]) == pytest.approx(float(moved[kind].Rect[3]))
        ink = moved["/Ink"]
        assert float(ink.InkList[0][1]) - float(ink.Rect[1]) == pytest.approx(3)
        assert session.undo()
        assert {str(a.Subtype): list(a.Rect) for a in doc.pdf.pages[0].obj.Annots} == before
        assert session.redo()
        output = tmp_path / "saved-annotations.pdf"
        save_atomic(doc, output, session=session)
        with pikepdf.open(output) as saved:
            annots = {str(a.Subtype): a for a in saved.pages[1].obj.Annots}
            assert {kind: list(a.Rect) for kind, a in annots.items()} == expected
            assert annots["/Link"].Dest[0].objgen == saved.pages[2].obj.objgen
            assert str(annots["/Text"].Contents) == "Review this part"
            assert "/AP" in annots["/Highlight"] and "/AP" in annots["/Ink"]
    finally:
        doc.close()



def form_fixture(path):
    from reportlab.lib.colors import magenta

    c = canvas.Canvas(str(path), pagesize=(360, 480))
    c.setFont("Helvetica", 12)
    c.drawString(35, 400, "First line of the paragraph")
    c.drawString(35, 385, "second line")
    c.drawString(35, 330, "Next paragraph")
    c.acroForm.textfield(name="review", value="Original",
                         x=48, y=275, width=135, height=25,
                         fillColor=magenta, borderColor=magenta)
    c.showPage()
    c.setPageSize((370, 490))
    c.drawString(35, 430, "Second page stays")
    c.save()

    # Model a widget whose field name, type and value are inherited.
    with pikepdf.open(io.BytesIO(path.read_bytes())) as pdf:
        widget = pdf.pages[0].obj.Annots[0]
        parent = pdf.make_indirect(pikepdf.Dictionary(Kids=pikepdf.Array([widget])))
        for key in ("/FT", "/T", "/V", "/DV", "/DA", "/Ff"):
            if key in widget:
                parent[key] = widget[key]
                del widget[key]
        widget.Parent = parent
        pdf.Root.AcroForm.Fields = pikepdf.Array([parent])
        pdf.save(path)
    return path


def test_reflow_moves_acroform_widget_and_preserves_fillability(tmp_path):
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw
    from pikepdf.form import Form
    from n1cepdf.edit.pdfium_edit import _wide

    doc = PdfDocument.open(form_fixture(tmp_path / "field.pdf"))
    try:
        session = EditSession(doc)
        run = next(r for r in session.inspect_page(0).blocks if r.text.startswith("First line"))
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        value = "\n".join(f"Continuation line {i:02d}" for i in range(29))
        preview = draft.build(value, session.catalog, preview=True)
        with pikepdf.open(io.BytesIO(preview.data)) as pdf:
            assert pdf.pages[1].obj.Annots[0].Parent.V == "Original"
        result = draft.build(value, session.catalog)
        widget = doc.pdf.pages[0].obj.Annots[0]
        original = list(widget.Rect)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        assert doc.pdf.pages[1].obj.Annots[0].objgen == widget.objgen
        assert widget.P.objgen == doc.pdf.pages[1].obj.objgen
        assert session.undo() and list(widget.Rect) == original
        assert session.redo()
        out = tmp_path / "moved-field.pdf"
        save_atomic(doc, out, session=session)
        with pikepdf.open(out) as saved:
            field = Form(saved)["review"]
            assert str(field.value) == "Original"
            moved_widget = saved.pages[1].obj.Annots[0]
            assert moved_widget.Parent.Kids[0].objgen == moved_widget.objgen
            l, b, r, t = map(float, moved_widget.Rect)
        filled = io.BytesIO()
        with pdfium.PdfDocument(out.read_bytes()) as reader:
            reader.init_forms()
            page = reader[1]
            try:
                form = reader.formenv
                x, y = (l + r) / 2, (b + t) / 2
                assert raw.FPDFPage_HasFormFieldAtPoint(form, page, x, y) == raw.FPDF_FORMFIELD_TEXTFIELD
                annot = raw.FPDFPage_GetAnnot(page, 0)
                try:
                    assert raw.FORM_SetFocusedAnnot(form, annot)
                finally:
                    raw.FPDFPage_CloseAnnot(annot)
                assert raw.FORM_SelectAllText(form, page)
                raw.FORM_ReplaceSelection(form, page, _wide("Filled after reflow"))
                assert raw.FORM_ForceToKillFocus(form)
                reader.save(filled)
            finally:
                page.close()
        with pikepdf.open(io.BytesIO(filled.getvalue())) as saved:
            assert str(Form(saved)["review"].value) == "Filled after reflow"
    finally:
        doc.close()



def test_reflow_reuses_existing_successor_without_flattening(tmp_path):
    doc = PdfDocument.open(flow_fixture(tmp_path / "reuse.pdf", same_size=True, link=False))
    try:
        session = EditSession(doc)
        run = next(r for r in session.inspect_page(0).blocks if r.text.startswith("First line"))
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        value = "\n".join(f"Line {i:02d}" for i in range(29))
        result = draft.build(value, session.catalog)
        assert result.reused_offsets == (1,)
        key = doc.page_key(1)
        before = session.inspect_page(1)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        assert doc.page_count == 2 and doc.page_key(1) == key
        lines = {r.text.strip(): r.baseline[1] for r in session.inspect_page(1).runs}
        assert lines["Line 28"] > lines["Next paragraph"] > lines["Second page stays"]
        assert session.undo() and session.inspect_page(1) == before
        assert session.redo() and doc.page_key(1) == key
    finally:
        doc.close()



def test_links_and_highlights_follow_unchanged_words_inside_reflow(tmp_path):
    from reportlab.pdfbase.pdfmetrics import stringWidth

    path = tmp_path / "anchors.pdf"
    c = canvas.Canvas(str(path), pagesize=(360, 480))
    phrase = "Read this linked phrase now."
    c.drawString(35, 400, phrase)
    l = 35 + stringWidth("Read this ", "Helvetica", 12) + 1
    r = l + stringWidth("linked phrase", "Helvetica", 12) - 2
    c.linkURL("https://example.test/anchor", (l, 398, r, 410))
    c.save()
    with pikepdf.open(io.BytesIO(path.read_bytes())) as pdf:
        key = pdf.pages[0].obj.objgen
        apply_layer(pdf, {0: [Markup(key, "highlight", ((l, 398, r, 410),))]})
        pdf.save(path)
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        run = session.inspect_page(0).runs[0]
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        result = draft.build(("Inserted text\n" * 29) + phrase, session.catalog)
        assert len(result.annotations) == 2
        assert all(move.page_offset == 1 and move.rect is not None for move in result.annotations)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        assert not doc.pdf.pages[0].obj.Annots
        moved = list(doc.pdf.pages[1].obj.Annots)
        assert str(moved[0].A.URI) == "https://example.test/anchor"
        assert len(moved[1].QuadPoints) == 8
        assert session.undo() and len(doc.pdf.pages[0].obj.Annots) == 2
        split = draft.build(("Inserted text\n" * 26) + "Read this linked\nphrase now.\nTrailing line", session.catalog)
        assert {move.page_offset for move in split.annotations} == {0, 1}
        assert sum(move.duplicate for move in split.annotations) == 2
        session.push(ReflowSwap(session, doc.page_key(0), split))
        for page in doc.pdf.pages:
            assert {str(a.Subtype) for a in page.obj.Annots} == {"/Link", "/Highlight"}
        assert session.undo() and len(doc.pdf.pages[0].obj.Annots) == 2
        with pytest.raises(EditRefused, match="covered by a link or highlight"):
            draft.build(phrase.replace("linked", "different"), session.catalog)
    finally:
        doc.close()


def test_reflow_preserves_choice_checkbox_and_widgets_shared_across_pages(tmp_path):
    from pikepdf.form import Form

    path = tmp_path / "controls.pdf"
    c = canvas.Canvas(str(path), pagesize=(360, 480))
    c.drawString(35, 400, "First line of the paragraph")
    c.drawString(35, 385, "second line")
    c.drawString(35, 330, "Next paragraph")
    c.acroForm.checkbox(name="approved", x=45, y=295, checked=True)
    c.acroForm.choice(name="category", x=85, y=275, options=["One", "Two"], value="Two")
    c.acroForm.textfield(name="shared", x=45, y=220, value="Shared value")
    c.showPage()
    c.drawString(35, 430, "Second page stays")
    c.save()
    with pikepdf.open(io.BytesIO(path.read_bytes())) as pdf:
        first, second = pdf.pages[0], pdf.pages[1]
        widget = first.obj.Annots[-1]
        child = pdf.make_indirect(pikepdf.Dictionary(widget))
        child.P = second.obj
        root = pdf.make_indirect(pikepdf.Dictionary(Kids=[widget, child]))
        for field in ("/FT", "/T", "/V", "/DV", "/DA", "/Ff"):
            if field in widget:
                root[field] = widget[field]
                del widget[field]
                del child[field]
        widget.Parent = child.Parent = root
        pdf.Root.AcroForm.Fields[-1] = root
        second.obj.Annots = pikepdf.Array([child])
        pdf.save(path)

    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        run = next(r for r in session.inspect_page(0).blocks if r.text.startswith("First line"))
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        result = draft.build("Long line\n" * 29, session.catalog)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        output = tmp_path / "controls-saved.pdf"
        save_atomic(doc, output, session=session)
        with pikepdf.open(output) as pdf:
            form = Form(pdf)
            assert form["approved"].checked
            form["approved"].checked = False
            assert not form["approved"].checked
            assert str(form["category"].value) == "Two"
            form["category"].value = "One"
            form["shared"].value = "Both widgets"
            widgets = [a for page in pdf.pages for a in page.obj.get("/Annots", ())
                       if a.get("/Parent") is not None and str(a.Parent.get("/T")) == "shared"]
            assert len(widgets) == 2 and widgets[0].Parent.objgen == widgets[1].Parent.objgen
            assert all(str(widget.Parent.V) == "Both widgets" for widget in widgets)
            assert widgets[0].P.objgen != widgets[1].P.objgen
    finally:
        doc.close()



def test_reflow_cascades_into_multiple_existing_pages(tmp_path):
    path = tmp_path / "cascade.pdf"
    c = canvas.Canvas(str(path), pagesize=(360, 480))
    c.drawString(35, 400, "Paragraph for reflow")
    c.drawString(35, 330, "Below first paragraph")
    c.showPage()
    for n in range(18):
        c.drawString(35, 435 - n * 24, f"Second page row {n:02d}")
    c.showPage()
    c.drawString(35, 430, "Third page remains editable")
    c.save()
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        keys = doc.page_keys()
        run = session.inspect_page(0).runs[0]
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        result = draft.build("\n".join(f"Inserted line {n:02d}" for n in range(35)), session.catalog)
        assert result.reused_offsets == (1, 2)
        assert not result.inserted_offsets
        session.push(ReflowSwap(session, keys[0], result))
        assert doc.page_keys() == keys
        page2 = {r.text.strip(): r.baseline[1] for r in session.inspect_page(1).runs}
        page3 = {r.text.strip(): r.baseline[1] for r in session.inspect_page(2).runs}
        assert page2["Inserted line 34"] > page2["Below first paragraph"] > page2["Second page row 00"]
        assert page3["Second page row 17"] > page3["Third page remains editable"]
        assert session.undo()
        assert len(session.inspect_page(2).runs) == 1
        assert session.redo() and doc.page_keys() == keys
    finally:
        doc.close()
