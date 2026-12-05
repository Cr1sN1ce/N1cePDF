import io

import pikepdf
import pytest
from reportlab.pdfgen.canvas import Canvas

from n1cepdf.core.document import PdfDocument
from n1cepdf.edit.flow_annotations import AnnotationMove, annotation_bands, move_annotations, restore_annotations
from n1cepdf.edit.flow_text import ReflowSwap, prepare_flow
from n1cepdf.edit.pdfium_edit import EditRefused
from n1cepdf.edit.session import EditSession


def test_tagged_link_keeps_parent_tree_and_updates_objr(tmp_path):
    path = tmp_path / "tagged link.pdf"
    canvas = Canvas(str(path))
    canvas.drawString(40, 700, "Link")
    canvas.linkURL("https://example.test", (40, 696, 80, 713))
    canvas.showPage()
    canvas.drawString(40, 700, "Destination page")
    canvas.save()
    with pikepdf.open(path) as pdf:
        source, destination = pdf.pages
        link = source.Annots[0]
        link.StructParent = 3
        ref = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.OBJR, Obj=link, Pg=source.obj))
        owner = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, K=ref, Pg=source.obj))
        leaf = pdf.make_indirect(pikepdf.Dictionary(Nums=pikepdf.Array([3, owner])))
        pdf.Root.StructTreeRoot = pikepdf.Dictionary(ParentTree=pikepdf.Dictionary(Kids=pikepdf.Array([leaf])))
        band, = annotation_bands(pdf, source)
        assert band.movable
        changes = move_annotations(pdf, 0, (AnnotationMove(band, 1, -25),))
        moved = destination.Annots[0]
        assert moved.objgen == link.objgen
        assert moved.P.objgen == ref.Pg.objgen == destination.obj.objgen
        assert owner.Pg.objgen == source.obj.objgen
        assert int(moved.StructParent) == 3 and leaf.Nums[1].objgen == owner.objgen
        restore_annotations(changes)
        assert ref.Pg.objgen == source.obj.objgen
        with pytest.raises(EditRefused, match="splitting a tagged annotation"):
            move_annotations(pdf, 0, (AnnotationMove(band, 1, -25),
                                      AnnotationMove(band, 1, -40, duplicate=True)))
        assert source.Annots[0].objgen == link.objgen and "/Annots" not in destination.obj


def test_signed_widget_outside_flow_stays_in_place_and_empty_signature_can_move(tmp_path):
    path = tmp_path / "signature.pdf"
    source = io.BytesIO()
    canvas = Canvas(source, pagesize=(400, 500))
    canvas.drawString(35, 410, "Editable paragraph")
    canvas.drawString(35, 315, "Text below")
    canvas.showPage()
    canvas.drawString(35, 430, "Next page")
    canvas.save()
    with pikepdf.open(source) as pdf:
        page = pdf.pages[0]
        signed = pdf.make_indirect(pikepdf.Dictionary(Subtype=pikepdf.Name.Widget,
            FT=pikepdf.Name.Sig, T="Signed", Rect=[295, 304, 375, 323],
            V=pikepdf.Dictionary(Type=pikepdf.Name.Sig)))
        empty = pdf.make_indirect(pikepdf.Dictionary(Subtype=pikepdf.Name.Widget,
            FT=pikepdf.Name.Sig, T="Empty", Rect=[35, 248, 125, 265]))
        page.obj.Annots = pikepdf.Array([signed, empty])
        pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([signed, empty]))
        bands = annotation_bands(pdf, page)
        assert not bands[0].movable and "digitally signed" in bands[0].limitation
        assert bands[1].movable
        with pytest.raises(EditRefused, match=r"Page 1, /Widget: digitally signed"):
            move_annotations(pdf, 0, (AnnotationMove(bands[0], 1, -10),))
        pdf.save(path)
    doc = PdfDocument.open(path)
    try:
        session = EditSession(doc)
        run = session.inspect_page(0).runs[0]
        draft = prepare_flow(doc.snapshot_bytes(), run, doc.page_crop_box(0), 0)
        result = draft.build("First line\nAnother line", session.catalog)
        session.push(ReflowSwap(session, doc.page_key(0), result))
        widgets = {str(widget.T): widget for widget in doc.pdf.pages[0].Annots}
        assert list(widgets["Signed"].Rect) == [295, 304, 375, 323]
        assert list(widgets["Empty"].Rect) != [35, 248, 125, 265]
    finally:
        doc.close()
