"""Edit consecutive tagged paragraphs in a detached copy of the original PDF."""
from __future__ import annotations

import io
from dataclasses import dataclass

import pikepdf

from ..core.document import PdfDocument
from ..core.file_manager import save_atomic
from .flow_annotations import _widget_limitations
from .flow_text import ReflowSwap, prepare_flow
from .pdfium_edit import EditRefused
from .session import EditSession


@dataclass(frozen=True)
class TaggedParagraph:
    source: object
    marker: int | None
    text: str
    cell: bool = False


@dataclass(frozen=True)
class TaggedSection:
    source: bytes
    page: int
    paragraphs: tuple[TaggedParagraph, ...]


def tagged_sections(data, index, cancel):
    with pikepdf.open(io.BytesIO(data)) as pdf:
        if "/StructParents" not in pdf.pages[index].obj or "digitally signed field" in _widget_limitations(pdf).values():
            return ()
        doc = PdfDocument.from_pikepdf(pdf)
        session = EditSession(doc)
        runs = sorted(session.inspect_page(index).blocks, key=lambda r: (-r.bbox[3], r.bbox[0]))
        sections, nearby = [], []

        def flush():
            if len(nearby) > 1:
                sections.append(TaggedSection(data, index, tuple(nearby)))
            nearby.clear()

        for run in runs:
            if cancel.is_set():
                return ()
            try:
                draft = prepare_flow(data, run, doc.page_crop_box(index), doc.page_rotation(index))
                marker = draft.replacement_mark
            except EditRefused:
                marker = None
            if marker is None or not draft.text.strip():
                flush()
                continue
            if nearby and (any(p.marker == marker[0] for p in nearby) or
                           abs(nearby[-1].source.baseline[0] - run.baseline[0]) > 16):
                flush()
            nearby.append(TaggedParagraph(run, marker[0], draft.text))
        flush()
        return tuple(sections)


def tagged_document(data, start_page, cancel):
    """Index all pages in one workspace; retain readable protected text in place."""
    from .flow_annotations import _parent_tree_entries
    from .reflow_structure import marker_for_run, object_markers
    from .tagged_table import cell_owner
    with pikepdf.open(io.BytesIO(data)) as pdf:
        if "/StructTreeRoot" not in pdf.Root or "digitally signed field" in _widget_limitations(pdf).values():
            return None
        doc = PdfDocument.from_pikepdf(pdf)
        session = EditSession(doc)
        paragraphs = []
        entries = _parent_tree_entries(pdf)
        for page in range(doc.page_count):
            if cancel.is_set():
                return None
            content = session.inspect_page(page)
            page_key = pdf.pages[page].obj.get("/StructParents")
            markers = object_markers(data, page) if page_key is not None else None
            owners = entries.get(page_key)
            cell_markers = {ids[0] for ids in markers or () if len(ids) == 1
                            and cell_owner(pdf, owners, ids[0]) is not None}
            cell_targets = {i for i, ids in enumerate(markers or ()) if len(ids) == 1 and ids[0] in cell_markers}

            def is_cell(run):
                return any(i in cell_targets for i, _, _ in run.targets)

            runs = list(content.blocks)
            if cell_targets:
                runs = [run for run in runs if not is_cell(run)]
                original_non_cells = {i for run in runs for i, _, _ in run.targets}
                split = inspect_tagged_page(data, page, markers)
                runs.extend(run for run in split.blocks
                            if not all(i in original_non_cells for i, _, _ in run.targets))
            seen = set()
            for run in sorted(runs, key=lambda run: (-round(run.baseline[1] / 2), run.bbox[0])):
                if cancel.is_set():
                    return None
                marker = None
                value = " ".join(line.text.strip() for line in (run.lines or (run,)))
                if markers is not None and not doc.page_rotation(page):
                    try:
                        match = marker_for_run(run, markers)
                        if match:
                            marker = match[0]
                    except EditRefused:
                        pass
                cell = marker in cell_markers
                if marker in seen and not cell:
                    marker = None
                if value.strip():
                    paragraphs.append(TaggedParagraph(run, marker, value, cell))
                    if marker is not None:
                        seen.add(marker)
        if any(p.marker is not None for p in paragraphs):
            return TaggedSection(data, start_page, tuple(paragraphs))
    return None


def inspect_tagged_page(data, page, markers):
    import pypdfium2
    from .pdfium_edit import inspect_page

    with pypdfium2.PdfDocument(data) as doc:
        return inspect_page(doc, page, markers=markers)


def write_tagged_section(section, values, output, cancel, joins=(), images=(), *, preview_page=None):
    from .flow_annotations import _parent_tree_entries
    from .flow_image import plan_image_layout
    from .objects import ImageBox
    from .tagged_join import join_tagged_paragraphs
    from .tagged_cross_page import join_across_pages
    from .tagged_table import rewrite_cell

    with pikepdf.open(io.BytesIO(section.source)) as pdf:
        doc = PdfDocument.from_pikepdf(pdf)
        session = EditSession(doc)
        keys = doc.page_keys()
        values = tuple(values)
        if len(values) != len(section.paragraphs):
            raise EditRefused("The tagged paragraph index changed.")

        def locate(data, paragraph):
            page = doc.index_of_key(keys[paragraph.source.page])
            from .reflow_structure import marker_for_run, object_markers

            last = (doc.index_of_key(keys[paragraph.source.page + 1])
                    if paragraph.source.page + 1 < len(keys) else doc.page_count)
            candidates = []
            for current in range(page, last):
                markers = object_markers(data, current)
                content = inspect_tagged_page(data, current, markers) if paragraph.cell else session.inspect_page(current)
                for run in content.blocks:
                    if abs(run.baseline[0] - paragraph.source.baseline[0]) > .12:
                        continue
                    try:
                        mark = marker_for_run(run, markers)
                    except EditRefused:
                        continue
                    if mark and mark[0] == paragraph.marker and run.text == paragraph.source.text:
                        candidates.append((run, content, mark[0]))
            if len(candidates) > 1:
                candidates = [(run, content, mark) for run, content, mark in candidates
                              if run.page == page and abs(run.baseline[1] - paragraph.source.baseline[1]) < .12]
            if len(candidates) != 1:
                raise EditRefused(f"Page {page + 1}: a text run no longer has a unique original position.")
            return candidates[0]

        def draft_at(data, paragraph):
            run, _, _ = locate(data, paragraph)
            draft = prepare_flow(data, run, doc.page_crop_box(run.page), doc.page_rotation(run.page))
            if not draft.replacement_mark or draft.replacement_mark[0] != paragraph.marker:
                raise EditRefused(f"Page {run.page + 1}: a paragraph no longer has its original structure tag.")
            return draft

        entries = _parent_tree_entries(pdf)

        def logical_paragraph(paragraph):
            page = pdf.pages[paragraph.source.page]
            owners = entries.get(page.obj.get("/StructParents"))
            marker = paragraph.marker
            if not isinstance(owners, pikepdf.Array) or marker is None or marker >= len(owners):
                return None
            item, visited = owners[marker], set()
            while isinstance(item, pikepdf.Dictionary) and item.objgen not in visited:
                if str(item.get("/S")) in ("/P", "/H", "/H1", "/H2", "/H3", "/H4", "/H5", "/H6"):
                    return item.objgen
                visited.add(item.objgen)
                item = item.get("/P")
            return None

        groups = {}
        occupied = {i for group in joins for i in group}
        for group in joins:
            first, last = (section.paragraphs[i] for i in (group[0], group[-1]))
            expanded = list(group)
            if first.source.page != last.source.page:
                owner = logical_paragraph(last)
                for i in range(group[-1] + 1, len(values)):
                    candidate = section.paragraphs[i]
                    if (owner is None or i in occupied or candidate.cell or candidate.source.page != last.source.page
                            or logical_paragraph(candidate) != owner):
                        break
                    expanded.append(i)
            groups[group[0]] = expanded
        members = {index for group in groups.values() for index in group[1:]}
        for index, (payload, width, height) in reversed(tuple(images)):
            if cancel.is_set():
                return False
            paragraph = section.paragraphs[index]
            key = keys[paragraph.source.page]
            page = doc.index_of_key(key)
            l, b, r, t = doc.page_crop_box(page)
            x = max(l + 12, min(paragraph.source.baseline[0], r - 54))
            y = min(t - 12, max(b + 76, paragraph.source.bbox[3]))
            scale = min(1, (r - x - 12) / width, 100 / height, (y - b - 12) / height)
            if scale <= 0:
                raise EditRefused(f"Page {page + 1}: there is no usable area for the image.")
            image = ImageBox(key, x, y - height * scale, x + width * scale, y, payload)
            session.add_object(image)
            session.commit(plan_image_layout(session, page, key, image, "block"))
        for index in reversed(range(len(values))):
            if cancel.is_set():
                return False
            if index in members:
                continue
            group = groups.get(index, (index,))
            paragraph = section.paragraphs[index]
            changes = len(group) > 1 or values[index] != paragraph.text
            if not changes:
                continue
            data = doc.snapshot_bytes()
            if len(group) > 1:
                parts = [section.paragraphs[i] for i in group]
                edited = [values[i] for i in group]
                if any(part.cell for part in parts):
                    raise EditRefused("Table cells have independent structure tags. Edit their contents separately.")
                if len({part.source.page for part in parts}) > 1:
                    join_across_pages(doc, data, [locate(data, part) for part in parts], edited, session.catalog)
                else:
                    drafts = [draft_at(data, part) for part in parts]
                    result = join_tagged_paragraphs(drafts, edited, session.catalog)
                    session.push(ReflowSwap(session, doc.page_key(drafts[0].run.page), result))
            elif paragraph.cell:
                run, content, marker = locate(data, paragraph)
                result = rewrite_cell(data, content, run, marker, values[index], session.catalog, doc.page_crop_box(run.page))
                session.push(ReflowSwap(session, doc.page_key(run.page), result, "Edit table cell"))
            else:
                draft = draft_at(data, paragraph)
                result = draft.build(values[index], session.catalog)
                session.push(ReflowSwap(session, doc.page_key(draft.run.page), result))
        if cancel.is_set():
            return False
        if preview_page is not None:
            start = doc.index_of_key(keys[preview_page])
            stop = (doc.index_of_key(keys[preview_page + 1])
                    if preview_page + 1 < len(keys) else doc.page_count)
            return doc.snapshot_bytes(), start, stop
        save_atomic(doc, output, session=session)
        return True
