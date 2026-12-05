"""Reflow continuous horizontal PDF text, including continuation pages."""
from __future__ import annotations

import io
from dataclasses import asdict, dataclass, replace
from statistics import median

import pikepdf
import pypdfium2 as pdfium

from ..core.pdfium_lock import locked
from . import pdfium_edit as pe
from .commands import ContentSwap
from .flow_annotations import (AnnotationBand, AnnotationMove, annotation_bands, move_annotations,
                               restore_annotations, touches_flow)
from .fonts import FontCatalog, metrics
from .geometry import Rect
from .flow_anchors import anchored_moves
from .objects import Comment, ImageBox, Ink, Markup, bbox, moved
from .session import TextStyle, default_style
from .writer import append_replacement_text, apply_layer, wrap_text


@dataclass(frozen=True)
class FlowBuild:
    data: bytes
    note: str
    annotations: tuple[AnnotationMove, ...]
    continuation_count: int = 0
    inserted_offsets: tuple[int, ...] = ()
    reused_offsets: tuple[int, ...] = ()
    image_recovery: dict | None = None
    replacement_mark: tuple[int, int] | tuple[tuple[int, int], ...] | None = None


@dataclass(frozen=True)
class FlowPage:
    data: bytes
    run: pe.TextRun
    content: pe.PageContent
    crop: Rect
    right: float
    leading: float
    downstream: tuple[pe.PageObjectInfo, ...]
    style: TextStyle
    annotations: tuple[AnnotationBand, ...]
    pending: tuple[Comment | ImageBox | Ink | Markup, ...]
    reuse_next: bool
    anchors: tuple
    protected_successors: frozenset[int]
    replacement_mark: tuple[int, int] | None = None

    @property
    def lines(self) -> tuple[pe.TextRun, ...]:
        return self.run.lines or (self.run,)

    @property
    def text(self) -> str:
        return " ".join(line.text.strip() for line in self.lines)

    @property
    def width(self) -> float:
        return self.right - self.run.baseline[0]

    def layout(self, value: str, catalog: FontCatalog):
        face, missing, note = catalog.resolve(self.style.family, self.style.bold, self.style.italic, value)
        if face is None or missing:
            raise pe.EditRefused("No available font covers this text.")
        if value == self.text:
            lines = [line.text for line in self.lines]
        else:
            lines = wrap_text(value, face.rl_name, self.style.size, self.width,
                              self.style.char_spacing, self.style.horizontal_scale) if value.strip() else []
        delta = (len(self.lines) - len(lines)) * self.leading
        if lines and value != self.text:
            last_bottom = self.run.baseline[1] - (len(lines) - 1) * self.leading
            last_bottom += metrics(face)[1] * self.style.size
            following_tops = [obj.bbox[3] for obj in self.downstream if obj.kind == "text"]
            if following_tops:
                # Ink bounds can overlap on tightly set baselines. Preserve
                # the following line and make room for the replacement's descenders.
                delta = min(delta, last_bottom - max(following_tops) - .25)
        return face, lines, delta, note

    def build(self, value: str, catalog: FontCatalog, *, preview: bool = False):
        face, lines, delta, note = self.layout(value, catalog)
        x, y = self.run.baseline
        placements = [(line, x, y - i * self.leading) for i, line in enumerate(lines)]
        return self.build_placements(face, placements, delta, note, preview=preview,
                                     relocate_anchors=value != self.text)

    def build_placements(self, face, placements, delta, note, *, preview=False, relocate_anchors=True,
                         recover_image=False):
        descent = metrics(face)[1] * self.style.size
        if ((placements and placements[-1][2] + descent < self.crop[1])
                or any(obj.bbox[1] + delta < self.crop[1] - .01 for obj in self.downstream)
                or any(band.bbox[1] + delta < self.crop[1] for band in self.annotations)):
            return self.paginate(face, placements, delta, note, descent, preview, recover_image=recover_image)
        targets = self.run.targets
        if delta and self.downstream:
            data = pe.reflow_objects(self.data, self.run.page, self.content, targets, self.downstream, delta)
        else:
            data = pe.remove_text_sources(self.data, self.run.page, self.content, targets)
        moves = tuple(AnnotationMove(band, 0, delta) for band in self.annotations) if delta else ()
        if self.anchors and relocate_anchors:
            moves += anchored_moves(self.anchors, self.lines,
                                    [(0, text, x, y) for text, x, y in placements],
                                    face, self.style)
        if not preview and placements:
            placements = [(text, x, y) for text, x, y in placements if text.strip()]
            data = append_replacement_text(data, self.run.page, placements, face, self.style, self.run.opacity,
                                           mcid=self.replacement_mark[0] if self.replacement_mark else None)
            pe.verify_replacement_text(data, self.run.page, placements)
        if moves or (preview and self.pending):
            with pikepdf.open(io.BytesIO(data)) as pdf:
                self._apply_preview_annotations(pdf, moves, preview)
                output = io.BytesIO()
                pdf.save(output)
                data = output.getvalue()
        return FlowBuild(data, note, moves, replacement_mark=self.replacement_mark)

    def _apply_preview_annotations(self, pdf, moves, preview):
        move_annotations(pdf, self.run.page, moves)
        if preview and self.pending:
            placements = {move.band.pending.id: move for move in moves if move.band.pending is not None}
            by_page = {}
            for obj in self.pending:
                move = placements.get(obj.id)
                offset, dy = (move.page_offset, move.dy) if move else (0, 0)
                by_page.setdefault(self.run.page + offset, []).append(moved(obj, 0, dy))
            apply_layer(pdf, by_page)

    def paginate(self, face, replacement, delta, note, descent, preview, *, recover_image=False):
        page = self.run.page
        floor, ceiling = self.crop[1] + 12, self.crop[3] - 12
        groups = [[]]
        placements = [[]]
        offset = 0.0

        def advance(bottom, top):
            nonlocal offset
            if bottom + offset >= floor:
                return
            if top - bottom > ceiling - floor:
                raise pe.EditRefused("An element is taller than the available continuation page.")
            groups.append([])
            placements.append([])
            offset = ceiling - top

        for text, x, baseline in replacement:
            advance(baseline + descent, baseline + self.style.size)
            placements[-1].append((text, x, baseline + offset))

        # Keep objects whose vertical bands overlap together, such as a figure
        # and its overlaid labels or the cells of a table row.
        bands = []
        moves = []
        for obj in sorted((*self.downstream, *self.annotations), key=lambda o: -o.bbox[3]):
            if bands and obj.bbox[3] > bands[-1][0] + .01:
                bottom, top, members = bands[-1]
                bands[-1] = (min(bottom, obj.bbox[1]), top, [*members, obj])
            else:
                bands.append((obj.bbox[1], obj.bbox[3], [obj]))
        for bottom, top, members in bands:
            advance(bottom + delta, top + delta)
            for obj in members:
                if isinstance(obj, AnnotationBand):
                    moves.append(AnnotationMove(obj, len(groups) - 1, delta + offset))
                else:
                    groups[-1].append((obj, delta + offset))

        moves.extend(anchored_moves(self.anchors, self.lines,
                                   [(i, text, x, y) for i, rows in enumerate(placements) for text, x, y in rows],
                                   face, self.style))
        original = {obj.index for obj in self.content.objects}
        targets = self.run.targets
        source_ids = {index for index, _, _ in targets}
        moving_ids = {obj.index for obj in self.downstream}
        results = []
        for index, (objects, text) in enumerate(zip(groups, placements)):
            kept = {obj.index for obj, _ in objects}
            dropped = (moving_ids if index == 0 else original) - kept - source_ids
            shift = objects[0][1] if objects else 0
            data = pe.reflow_objects(self.data, page, self.content, targets,
                                     tuple(obj for obj, _ in objects), shift, drop=dropped)
            text = [line for line in text if line[0].strip()]
            if text and (index or not preview):
                data = append_replacement_text(data, page, text, face, self.style, self.run.opacity,
                                               mcid=self.replacement_mark[0] if self.replacement_mark else None)
                pe.verify_replacement_text(data, page, text)
            results.append(data)

        recovery = None
        with pikepdf.open(io.BytesIO(results[0])) as pdf:
            for index, data in enumerate(results[1:], start=1):
                with pikepdf.open(io.BytesIO(data)) as donor:
                    continuation = donor.pages[page]
                    for key in ("/Annots", "/StructParents", "/Tabs"):
                        if key in continuation.obj:
                            del continuation.obj[key]
                    pdf.pages.insert(page + index, continuation)
            count = len(results) - 1
            inserted = list(range(1, count + 1))
            reused = []
            if count and self.reuse_next and not recover_image and not self.replacement_mark:
                from .flow_merge import reuse_successor
                annotation_bottoms = [(m.rect or m.band.bbox)[1] + m.dy
                                      for m in moves if m.page_offset == count]
                successor = 1
                while successor not in self.protected_successors:
                    ok, tail = reuse_successor(pdf, page + count, self.crop, annotation_bottoms)
                    if not ok:
                        break
                    reused.append(inserted.pop())
                    if not tail:
                        break
                    count += 1
                    successor += 1
                    inserted.append(count)
                    annotation_bottoms = []
            if recover_image and not preview:
                from .image_pagination import annotation_origins, pagination_record
                from .image_recovery import recovery_step
                original_annots = annotation_origins(pdf, page, moves)
                self._apply_preview_annotations(pdf, tuple(moves), preview)
                flattened = [placement for rows in placements for placement in rows]
                original_lines = [(line.text, *line.baseline) for line in self.lines]
                text_record = recovery_step(original_lines, flattened, (), 0)
                if text_record:
                    recovery = pagination_record(pdf, page, groups, moves, original_annots)
                    if recovery is not None:
                        recovery["wrapped_text"] = {
                            "before": text_record["before"], "hash": text_record["hash"],
                            "after": [[offset, *coords] for offset, coords in zip(
                                (i for i, rows in enumerate(placements) for _row in rows),
                                text_record["after"], strict=True)],
                            "style": asdict(self.style), "opacity": self.run.opacity,
                        }
            else:
                self._apply_preview_annotations(pdf, tuple(moves), preview)
            output = io.BytesIO()
            pdf.save(output)
        return FlowBuild(output.getvalue(), note, tuple(moves), count, tuple(inserted), tuple(reused),
                         recovery, self.replacement_mark)


class ReflowSwap(ContentSwap):
    def __init__(self, session, key, result: FlowBuild, title="Reflow text"):
        super().__init__(session, key, result.data, title)
        self._moves = result.annotations
        self._insert_offsets = result.inserted_offsets
        self._reuse_offsets = result.reused_offsets
        self._next_swaps = []
        self._annotation_changes = []
        self._structure_changes = []
        self._replacement_mark = result.replacement_mark
        self._layer_changes = []
        self._inserted = None

    def _continuations(self, pos):
        pdf = self.session.doc.pdf
        with pikepdf.open(io.BytesIO(self.new_bytes)) as donor:
            pages = []
            for i in self._insert_offsets:
                page = donor.pages[pos + i].obj
                # Move the original objects during commit so destinations and
                # annotation relationships still point into the live document.
                if "/Annots" in page:
                    del page["/Annots"]
                pages.append(pikepdf.Page(pdf.copy_foreign(page)))
            return pages

    def do(self):
        pdf = self.session.doc.pdf
        pos = self.session.doc.index_of_key(self.key)
        from .reflow_structure import apply_mark_migration, plan_mark_migration
        migration = plan_mark_migration(pdf, pos, self.new_bytes, (*self._insert_offsets, *self._reuse_offsets),
                                        self._replacement_mark)
        self._structure_changes = []
        if self._inserted is None:
            self._inserted = self._continuations(pos)
        super().do()
        inserted = []
        try:
            for offset, page in zip(self._insert_offsets, self._inserted):
                pdf.pages.insert(pos + offset, page)
                inserted.append(offset)
            for offset in self._reuse_offsets:
                i = pos + offset
                self._next_swaps.append((offset, pe.graft_page(pdf, i, self.new_bytes)))
            self._layer_changes = [
                (obj, replace(moved(obj, 0, move.dy),
                              page_key=self.session.doc.page_key(pos + move.page_offset)))
                for move in self._moves if (obj := move.band.pending) is not None
            ]
            if any(self.session.layer.get(old.id) != old for old, _ in self._layer_changes):
                raise pe.EditRefused("An added object changed while preparing reflow.")
            self._structure_changes = apply_mark_migration(pdf, pos, migration)
            self._annotation_changes = move_annotations(pdf, pos, self._moves)
            for _, new in self._layer_changes:
                self.session.layer.replace(new)
        except Exception:
            restore_annotations(self._structure_changes)
            self._restore_successors(pos)
            for offset in reversed(inserted):
                del pdf.pages[pos + offset]
            super().undo()
            raise

    def _restore_successors(self, pos):
        for offset, swap in self._next_swaps:
            pe.restore_page(self.session.doc.pdf, pos + offset, swap)
        self._next_swaps.clear()

    def undo(self):
        pos = self.session.doc.index_of_key(self.key)
        restore_annotations(self._annotation_changes)
        restore_annotations(self._structure_changes)
        self._restore_successors(pos)
        for old, _ in self._layer_changes:
            self.session.layer.replace(old)
        for offset in reversed(self._insert_offsets):
            del self.session.doc.pdf.pages[pos + offset]
        super().undo()


@locked
def prepare_flow(data: bytes, run: pe.TextRun, crop: Rect, rotation: int,
                 pending: tuple[Comment | ImageBox | Ink | Markup, ...] = (), *, reuse_next=True,
                 protected_successors: frozenset[int] = frozenset(), fixed_image: int | None = None) -> FlowPage:
    if (rotation or abs(run.rotation) > .1 or run.skewed or run.render_mode != 0
            or run.opacity < .99 or min(run.matrix_scale) <= 0):
        raise pe.EditRefused("Reflow requires upright horizontal text with a solid fill.")
    with pdfium.PdfDocument(data) as doc:
        content = pe.inspect_page(doc, run.page)
    if run not in content.blocks and run not in content.runs:
        raise pe.EditRefused("The selected paragraph changed. Select it again.")
    left, bottom, right, top = run.bbox
    lane_left, lane_right = crop[0], crop[2]
    for neighbor in content.blocks:
        if neighbor == run or neighbor.bbox[1] >= top or neighbor.bbox[3] <= bottom:
            continue
        if not any(other != neighbor and abs(other.baseline[0] - neighbor.baseline[0]) < 2
                   and other.bbox[3] < neighbor.bbox[1] for other in content.blocks):
            continue
        # A wide gutter separates columns; a small gap may just be mixed styles.
        if neighbor.bbox[2] < left - 1.5 * run.font_size:
            lane_left = max(lane_left, (neighbor.bbox[2] + left) / 2)
        if neighbor.bbox[0] > right + 1.5 * run.font_size:
            lane_right = min(lane_right, (neighbor.bbox[0] + right) / 2)

    def in_lane(rect):
        return rect[0] < lane_right and rect[2] > lane_left

    with pikepdf.open(io.BytesIO(data)) as pdf:
        source = pdf.pages[run.page]
        bands = tuple(band for band in annotation_bands(pdf, source) if in_lane(band.bbox))
        anchors = []
        for band in bands:
            if not touches_flow(band, (run.bbox,)):
                continue
            if band.movable and len(band.indexes) == 1:
                annot = source.obj.Annots[band.indexes[0]]
                kind = str(annot.get("/Subtype"))
                if kind in ("/Link", "/Highlight", "/Underline", "/StrikeOut", "/Squiggly"):
                    quads = list(map(float, annot.get("/QuadPoints", ())))
                    rects = []
                    for i in range(0, len(quads) - 7, 8):
                        xs, ys = quads[i:i+8:2], quads[i+1:i+8:2]
                        rects.append((min(xs), min(ys), max(xs), max(ys)))
                    anchors.append((band, tuple(rects) or (band.bbox,)))
    bands += tuple(AnnotationBand((), bbox(obj), (), True, obj) for obj in pending if in_lane(bbox(obj)))
    x, _ = run.baseline
    _, bottom, _, top = run.bbox
    size = run.font_size
    lines = run.lines or (run,)
    leading = median([a.baseline[1] - b.baseline[1] for a, b in zip(lines, lines[1:])]) if run.lines else size * 1.2
    original = {index for index, _, _ in run.targets}
    following_text = {
        index for line in content.runs
        if abs(line.rotation) <= .1 and not line.skewed
        and lines[-1].baseline[1] - line.baseline[1] >= .65 * min(size, line.font_size)
        and line.bbox[3] < top
        for index, _, _ in line.targets
    }
    for band in bands:
        if touches_flow(band, (run.bbox,)) and not any(band == a for a, _ in anchors):
            raise pe.EditRefused(f"Page {run.page + 1}: an annotation overlaps this paragraph"
                                 f"{' (' + band.limitation + ')' if band.limitation else ''}.")
    downstream = []
    first_text = min(i.index for i in content.objects if i.kind == "text")
    right_limit = lane_right - 1
    for obj in content.objects:
        if obj.index in original or obj.index == fixed_image or not in_lane(obj.bbox):
            continue
        l, b, r, t = obj.bbox
        # A frame/background drawn before the text can surround the entire
        # writing area. Keep it at its original coordinates.
        if (obj.kind == "path" and obj.index < first_text and l <= x + .5
                and r >= run.bbox[2] - .5 and b < bottom - size and t > top + size
                and r - l > .75 * (crop[2] - crop[0]) and t - b > .75 * (crop[3] - crop[1])):
            continue
        if obj.kind == "image" and b < top - .25 and t > bottom + .25:
            if r <= x - 2:
                continue
            if l >= run.bbox[2] + 2:
                right_limit = min(right_limit, l - 2)
                continue
        if t <= bottom + .25 or obj.index in following_text:
            if obj.kind not in ("text", "path", "image", "form"):
                raise pe.EditRefused("This page contains an unsupported object below the paragraph.")
            downstream.append(obj)
        elif b < top - .25:
            raise pe.EditRefused("This paragraph shares its area with other content. Use Edit Text for this layout.")

    inferred_margin = max(12.0, x - crop[0])
    right = max(run.bbox[2] + 2, crop[2] - inferred_margin)
    right = min(right, right_limit)
    if right - x < size:
        raise pe.EditRefused("There is no usable text width on this page.")
    style = replace(default_style(run), size=size, color=run.color,
                    char_spacing=run.char_spacing * run.matrix_scale[1],
                    horizontal_scale=100 * run.matrix_scale[0] / run.matrix_scale[1])
    downstream_bands = tuple(band for band in bands if band.bbox[3] <= bottom and (
        band.movable or touches_flow(band, (obj.bbox for obj in downstream))))
    from .reflow_structure import replacement_marker
    return FlowPage(data, run, content, crop, right, leading, tuple(downstream), style, downstream_bands, pending,
                    reuse_next, tuple(anchors), protected_successors, replacement_marker(data, run))
