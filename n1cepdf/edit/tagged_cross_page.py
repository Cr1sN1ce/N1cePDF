"""Join adjacent source pages without renumbering their existing MCIDs."""
from __future__ import annotations

import io
from dataclasses import dataclass

import pikepdf

from . import pdfium_edit as pe
from .flow_annotations import _parent_tree_entries, annotation_bands, page_marked_ids
from .reflow_structure import apply_mark_migration, marked_objects, plan_mark_migration
from .tagged_join import layout_join
from .tagged_table import intersects, run_style
from .writer import append_replacement_text


@dataclass(frozen=True)
class Span:
    run: pe.TextRun
    style: object


def join_across_pages(doc, data, resolved, values, catalog):
    (first, left_content, _), *followers = resolved
    second, right_content, _ = followers[0]
    if second.page != first.page + 1 or any(run.page != second.page for run, _, _ in followers):
        raise pe.EditRefused("The joined text must occupy two adjacent pages.")
    if doc.page_rotation(first.page) or doc.page_rotation(second.page):
        raise pe.EditRefused("A cross-page join requires two upright pages.")
    spans = [Span(run, run_style(run)) for run, _, _ in resolved]
    for run, _, _ in resolved:
        if any(intersects(band.bbox, run.bbox) for band in annotation_bands(doc.pdf, doc.pdf.pages[run.page])):
            raise pe.EditRefused(f"Page {run.page + 1}: an annotation is anchored in this paragraph.")

    leading = max(span.style.size for span in spans) * 1.24
    pages = (doc.pdf.pages[first.page], doc.pdf.pages[second.page])

    def placement(host_index):
        run, content, _ = resolved[host_index]
        crop = doc.page_crop_box(run.page)
        x, y = run.baseline
        right = crop[2] - max(12, x - crop[0])
        faces, rows, _, bottom = layout_join(spans, values, catalog, x, y, right, leading)
        if not all(rows) or bottom < crop[1] + 12:
            return None
        ids = {i for candidate, _, _ in resolved if candidate.page == run.page
               for i, _, _ in candidate.targets}
        area = (x, bottom, right, y + max(span.style.size for span in spans))
        if any(intersects(area, o.bbox) and o.index not in ids and o.kind in ("text", "image", "form")
               for o in content.objects):
            return None
        if any(intersects(area, band.bbox) for band in annotation_bands(doc.pdf, doc.pdf.pages[run.page])):
            return None
        return faces, rows

    chosen = placement(0)
    if chosen is not None:
        host_page, donor_page = first.page, second.page
        host_content, donor_content = left_content, right_content
        target, source = pages
    else:
        chosen = placement(1)
        if chosen is None:
            raise pe.EditRefused("The joined text does not fit on either page without overlapping existing content.")
        host_page, donor_page = second.page, first.page
        host_content, donor_content = right_content, left_content
        source, target = pages
    faces, rows = chosen
    resident = [(run, mark) for run, _, mark in resolved if run.page == host_page]
    moved = [(run, mark) for run, _, mark in resolved if run.page == donor_page]
    entries = _parent_tree_entries(doc.pdf)
    source_owners = entries.get(source.obj.get("/StructParents"))
    target_owners = entries.get(target.obj.get("/StructParents"))
    if not isinstance(source_owners, pikepdf.Array) or not isinstance(target_owners, pikepdf.Array):
        raise pe.EditRefused("The paragraph has no verified structure owner.")

    def child_update(mark):
        if not 0 <= mark < len(source_owners) or not isinstance(source_owners[mark], pikepdf.Dictionary):
            raise pe.EditRefused("The relocated text has no verified structure owner.")
        owner = source_owners[mark]
        original = owner.get("/K")
        children = list(original) if isinstance(original, pikepdf.Array) else [original]

        def matches(child):
            if isinstance(child, int):
                return child == mark and owner.get("/Pg") is not None and owner.Pg.objgen == source.obj.objgen
            if not isinstance(child, pikepdf.Dictionary) or child.get("/Type") != "/MCR" or "/Stm" in child:
                return False
            page = child.get("/Pg", owner.get("/Pg"))
            return page is not None and page.objgen == source.obj.objgen and child.get("/MCID") == mark

        positions = [i for i, kid in enumerate(children) if matches(kid)]
        if len(positions) != 1:
            raise pe.EditRefused("The relocated paragraph's structure reference is ambiguous.")
        return owner, children, positions[0]

    updates = [child_update(mark) for _, mark in moved]
    if len({owner.objgen for owner, _, _ in updates}) != len(updates):
        raise pe.EditRefused("The relocated text fragments share an ambiguous structure owner.")
    host_targets = tuple(target for run, _ in resident for target in run.targets)
    donor_targets = tuple(target for run, _ in moved for target in run.targets)
    new_marker = max(len(target_owners), max(page_marked_ids(target), default=-1) + 1)
    new_marks = list(range(new_marker, new_marker + len(moved)))
    relocated = dict(zip((mark for _, mark in moved), new_marks, strict=True))
    host_data = pe.remove_text_sources(data, host_page, host_content, host_targets)
    for (run, _, mark), span, face, placements in zip(resolved, spans, faces, rows, strict=True):
        if run.page == donor_page:
            mark = relocated[mark]
        host_data = append_replacement_text(host_data, host_page, placements, face, span.style,
                                            span.run.opacity, mcid=mark)
    pe.verify_replacement_text(host_data, host_page, [row for part in rows for row in part])
    before = marked_objects(data, host_page)
    after = marked_objects(host_data, host_page)
    if not all(after.pop(mark, None) for mark in new_marks):
        raise pe.EditRefused("A joined text fragment lost its marked-content mapping.")
    for run, mark in resident:
        if after.get(mark, 0) < before[mark] - len(run.targets):
            raise pe.EditRefused("A joined text fragment lost its marked-content mapping.")
        before.pop(mark, None)
        after.pop(mark, None)
    if before != after:
        raise pe.EditRefused("Joining would modify another structure tag.")

    donor_data = pe.remove_text_sources(data, donor_page, donor_content, donor_targets)
    replacements = tuple((mark, len(run.targets)) for run, mark in moved)
    donor_plan = plan_mark_migration(doc.pdf, donor_page, donor_data, (), replacements)
    pe.graft_page(doc.pdf, host_page, host_data)
    pe.graft_page(doc.pdf, donor_page, donor_data)
    # Keep the old association for any remaining/empty source marks.
    apply_mark_migration(doc.pdf, donor_page, donor_plan)
    with pikepdf.open(io.BytesIO(data)) as original_pdf:
        missing = page_marked_ids(original_pdf.pages[host_page]) - page_marked_ids(target)
    if missing:
        target.contents_add(b"".join(f"/Span <</MCID {i}>> BDC EMC\n".encode() for i in sorted(missing)))
    while len(target_owners) < new_marker:
        target_owners.append(None)
    for mark, (owner, children, position) in zip(new_marks, updates, strict=True):
        target_owners.append(owner)
        children.insert(position + 1, pikepdf.Dictionary(Type=pikepdf.Name.MCR, Pg=target.obj, MCID=mark))
        owner.K = pikepdf.Array(children)
    doc.mark_modified()
