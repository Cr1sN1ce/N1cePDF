"""Tagged table edits keep merged-cell roles and neighboring page content."""
import io
from threading import Event

import pikepdf
import pytest
from reportlab.pdfgen.canvas import Canvas

from n1cepdf.core.renderer import PageRenderer
from n1cepdf.edit.flow_annotations import _parent_tree_entries, page_marked_ids
from n1cepdf.edit.tagged_sections import tagged_document, write_tagged_section


@pytest.mark.parametrize("ruled", [True, False])
def test_edit_tagged_merged_table_cell(tmp_path, ruled):
    source = io.BytesIO()
    canvas = Canvas(source, pagesize=(250, 220))
    # The header spans both columns. The vertical divider starts below it.
    if ruled:
        for y in (170, 135, 100):
            canvas.line(20, y, 230, y)
        for x in (20, 230):
            canvas.line(x, 100, x, 170)
        canvas.line(120, 100, 120, 135)
    for mark, x, y, text in ((0, 28, 155, "Merged"), (1, 28, 122, "Left value"),
                             (2, 128, 122, "Right value")):
        canvas.addLiteral(f"/Span <</MCID {mark}>> BDC")
        canvas.drawString(x, y, text)
        canvas.addLiteral("EMC")
    canvas.save()

    with pikepdf.open(source) as pdf:
        page = pdf.pages[0].obj
        page.StructParents = 0
        root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
        table = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Table, P=root))
        header, body = (pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.TR, P=table)) for _ in range(2))
        owners = [pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.TH if i == 0 else pikepdf.Name.TD,
                                                     P=header if i == 0 else body, Pg=page, K=i))
                  for i in range(3)]
        owners[0].A = pikepdf.Dictionary(O=pikepdf.Name.Table, ColSpan=2, Scope=pikepdf.Name.Column)
        header.K = owners[0]
        body.K = pikepdf.Array(owners[1:])
        table.K = pikepdf.Array([header, body])
        root.K = table
        root.ParentTree = pikepdf.Dictionary(Nums=pikepdf.Array([0, pikepdf.Array(owners)]))
        pdf.Root.StructTreeRoot = root
        pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
        tagged = io.BytesIO()
        pdf.save(tagged)

    section = tagged_document(tagged.getvalue(), 0, Event())
    assert section is not None
    assert all(p.cell for p in section.paragraphs)
    output = tmp_path / "edited.pdf"
    values = ("Longer merged header" if ruled else "Merged", "New left value", "Right value")
    assert write_tagged_section(section, values, output, Event())

    with pikepdf.open(output) as reopened:
        entries = _parent_tree_entries(reopened)
        assert page_marked_ids(reopened.pages[0]) == {0, 1, 2}
        assert entries[0][0].A.ColSpan == 2
        assert str(entries[0][0].A.Scope) == "/Column"
    renderer = PageRenderer(output.read_bytes())
    try:
        assert all(text in " ".join(renderer.page_text(0).split()) for text in values)
    finally:
        renderer.close()


def test_cross_page_join_uses_next_page_when_previous_page_is_full(tmp_path):
    source = io.BytesIO()
    canvas = Canvas(source, pagesize=(250, 220))
    for y, text in ((20, "End of the first page"),
                    (194, "The next paragraph has enough words to wrap across several lines.")):
        canvas.addLiteral("/P <</MCID 0>> BDC")
        canvas.drawString(20, y, text)
        canvas.addLiteral("EMC")
        canvas.showPage()
    canvas.save()
    with pikepdf.open(source) as pdf:
        root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
        owners, entries = [], []
        for i, page in enumerate(pdf.pages):
            page.obj.StructParents = i
            owner = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.P, P=root, Pg=page.obj, K=0))
            owners.append(owner)
            entries.extend((i, pikepdf.Array([owner])))
        root.K = pikepdf.Array(owners)
        root.ParentTree = pikepdf.Dictionary(Nums=pikepdf.Array(entries))
        pdf.Root.StructTreeRoot = root
        tagged = io.BytesIO()
        pdf.save(tagged)
    section = tagged_document(tagged.getvalue(), 0, Event())
    assert section is not None
    output = tmp_path / "joined.pdf"
    values = tuple(p.text for p in section.paragraphs)
    assert write_tagged_section(section, values, output, Event(), ((0, 1),))
    with pikepdf.open(output) as reopened:
        entries = _parent_tree_entries(reopened)
        assert page_marked_ids(reopened.pages[0]) == {0}
        assert page_marked_ids(reopened.pages[1]) == {0, 1}
        assert entries[0][0].objgen == entries[1][1].objgen
    renderer = PageRenderer(output.read_bytes())
    try:
        assert not renderer.page_text(0).strip()
        assert "End of the first page" in renderer.page_text(1)
    finally:
        renderer.close()


@pytest.mark.parametrize("line_count", [5, 18])
def test_paginate_grown_row_with_rowspan_and_colspan(tmp_path, line_count):
    source = io.BytesIO()
    canvas = Canvas(source, pagesize=(240, 180))
    for y in (140, 100, 30):
        canvas.line(20, y, 220, y)
    for x in (20, 220):
        canvas.line(x, 30, x, 140)
    canvas.line(112, 30, 112, 100)
    canvas.line(112, 65, 220, 65)
    for mark, x, y, value in ((0, 28, 126, "Merged heading"), (1, 28, 82, "Spanning cell"),
                              (2, 119, 82, "Main value"), (3, 119, 48, "Lower cell")):
        canvas.addLiteral(f"/Span <</MCID {mark}>> BDC")
        canvas.drawString(x, y, value)
        canvas.addLiteral("EMC")
    canvas.save()

    with pikepdf.open(source) as pdf:
        page = pdf.pages[0].obj
        page.StructParents = 0
        root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
        table = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Table, P=root))
        rows = [pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.TR, P=table)) for _ in range(3)]
        owners = [pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.TH if i == 0 else pikepdf.Name.TD,
                                                    P=rows[(0, 1, 1, 2)[i]], Pg=page, K=i))
                  for i in range(4)]
        owners[0].A = pikepdf.Dictionary(O=pikepdf.Name.Table, ColSpan=2)
        owners[1].A = pikepdf.Dictionary(O=pikepdf.Name.Table, RowSpan=2)
        rows[0].K, rows[1].K, rows[2].K = owners[0], pikepdf.Array(owners[1:3]), owners[3]
        table.K = pikepdf.Array(rows)
        root.K = table
        root.ParentTree = pikepdf.Dictionary(Nums=pikepdf.Array([0, pikepdf.Array(owners)]))
        annotation = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link,
                                                          P=page, Rect=[119, 46, 165, 60],
                                                          A=pikepdf.Dictionary(S=pikepdf.Name.URI, URI="https://example.test")))
        annotation.StructParent = 1
        page.Annots = pikepdf.Array([annotation])
        link = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.Link, P=owners[3], Pg=page,
                            K=pikepdf.Dictionary(Type=pikepdf.Name.OBJR, Obj=annotation, Pg=page)))
        owners[3].K = pikepdf.Array([3, link])
        root.ParentTree.Nums.extend([1, link])
        root.ParentTreeNextKey = 2
        pdf.Root.StructTreeRoot = root
        tagged = io.BytesIO()
        pdf.save(tagged)

    section = tagged_document(tagged.getvalue(), 0, Event())
    values = tuple("Main value\n" + "\n".join(["More text"] * line_count) if p.marker == 2 else p.text
                   for p in section.paragraphs)
    output = tmp_path / "expanded.pdf"
    assert write_tagged_section(section, values, output, Event())
    with pikepdf.open(output) as reopened:
        page_count = len(reopened.pages)
        assert page_count == (2 if line_count == 5 else 3)
        entries = _parent_tree_entries(reopened)
        assert entries[reopened.pages[0].obj.StructParents][0].A.ColSpan == 2
        assert entries[reopened.pages[1].obj.StructParents][1].A.RowSpan == 2
        owner = entries[reopened.pages[1].obj.StructParents][2]
        for page in list(reopened.pages)[1:]:
            if 2 in page_marked_ids(page):
                assert entries[page.obj.StructParents][2].objgen == owner.objgen
        from n1cepdf.edit.flow_annotations import _tagged_reference
        page = reopened.pages[-1]
        assert str(page.Annots[0].A.URI) == "https://example.test"
        assert _tagged_reference(entries, page.Annots[0], page.obj)
    renderer = PageRenderer(output.read_bytes())
    try:
        assert "Merged heading" in renderer.page_text(0)
        assert "Spanning cell" in renderer.page_text(1)
        assert "Lower cell" in renderer.page_text(page_count - 1)
        assert sum(renderer.page_text(i).count("More text") for i in range(page_count)) == line_count
    finally:
        renderer.close()
