"""Reattach link and text markup geometry to unchanged words in an edited paragraph."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from reportlab.pdfbase.pdfmetrics import stringWidth

from .flow_annotations import AnnotationMove
from .pdfium_edit import EditRefused


def _word_rows(lines):
    return [(row, word) for row, text in enumerate(lines) for word in re.finditer(r"\S+", text)]


def anchored_moves(anchors, run_lines, placements, face, style):
    if not anchors:
        return ()
    original = [line.text.strip() for line in run_lines]
    new_lines = [text for _, text, _, _ in placements]
    old_words, new_words = _word_rows(original), _word_rows(new_lines)
    matcher = SequenceMatcher(a=[w.group() for _, w in old_words],
                              b=[w.group() for _, w in new_words], autojunk=False)
    mapping = {block.a + i: block.b + i for block in matcher.get_matching_blocks() for i in range(block.size)}

    def width(text):
        return (stringWidth(text, face.rl_name, style.size)
                + max(0, len(text) - 1) * style.char_spacing) * style.horizontal_scale / 100

    result = []
    for band, rectangles in anchors:
        spans = {}
        original_words = []
        for idx, (row, word) in enumerate(old_words):
            line = run_lines[row]
            x, _ = line.baseline
            ratio = (line.bbox[2] - x) / max(width(original[row]), .01)
            left = x + width(original[row][:word.start()]) * ratio
            right = x + width(original[row][:word.end()]) * ratio
            if not any(l < right and r > left and b < line.bbox[3] and t > line.bbox[1]
                       for l, b, r, t in rectangles):
                continue
            original_words.append(idx)
            if idx not in mapping:
                raise EditRefused("Keep the words covered by a link or highlight to preserve its anchor.")
            new_row, new_word = new_words[mapping[idx]]
            spans.setdefault(new_row, []).append(new_word)
        if not spans:
            raise EditRefused("Could not associate the annotation with words in this paragraph.")
        positions = [mapping[i] for i in original_words]
        if positions != list(range(positions[0], positions[-1] + 1)):
            raise EditRefused("Insert text outside the annotated phrase to preserve its anchor.")
        groups = {}
        for row, words in sorted(spans.items()):
            page, text, x, y = placements[row]
            left = x + width(text[:words[0].start()])
            right = x + width(text[:words[-1].end()])
            top, bottom = y + style.size * .85, y - style.size * .23
            groups.setdefault(page, []).extend((left, top, right, top, left, bottom, right, bottom))
        for n, (page, quads) in enumerate(groups.items()):
            rect = (min(quads[::2]), min(quads[1::2]), max(quads[::2]), max(quads[1::2]))
            result.append(AnnotationMove(band, page, 0, rect, tuple(quads), duplicate=n > 0))
    return tuple(result)
