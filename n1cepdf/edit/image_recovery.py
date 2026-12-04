"""Reverse recorded wrapping using positions and hashes, without retaining old PDF text."""
from __future__ import annotations

import hashlib
import json
import math

from . import pdfium_edit as pe
from .session import default_style
from .writer import append_replacement_text


def _normalized(text):
    return " ".join(text.split())


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def recovery_step(original, wrapped, shifted, delta):
    before = [(_normalized(text), x, y) for text, x, y in original]
    after = [(_normalized(text), x, y) for text, x, y in wrapped]
    original_text = " ".join(text for text, _, _ in before)
    if original_text != " ".join(text for text, _, _ in after):
        return None
    if not before and (not shifted or not delta):
        return {}
    return {
        "before": [[x, y, len(text)] for text, x, y in before],
        "after": [[x, y, len(text)] for text, x, y in after],
        "hash": _hash(original_text),
        "delta": delta,
        "objects": [[obj.kind, obj.bbox[0], obj.bbox[1] + delta, obj.bbox[2], obj.bbox[3] + delta]
                    for obj in shifted] if delta else [],
    }


def _position(value, count):
    return isinstance(value, list) and len(value) == count and all(
        isinstance(n, (int, float)) and math.isfinite(n) and abs(n) < 10_000_000 for n in value)


def restore_image_text(session, data, page, record):
    try:
        steps = json.loads(record)
        if not isinstance(steps, list) or len(steps) > 200:
            raise ValueError
        for step in reversed(steps):
            data = _restore_step(session, data, page, step)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError) as error:
        raise pe.EditRefused("The saved image wrapping information is invalid.") from error
    return data


def _restore_step(session, data, page, step):
    before, after, delta, objects = (step[key] for key in ("before", "after", "delta", "objects"))
    if (not _position([delta], 1) or not all(_position(row, 3) for row in (*before, *after))
            or not all(isinstance(obj, list) and len(obj) == 5 and isinstance(obj[0], str)
                       and _position(obj[1:], 4) for obj in objects)):
        raise ValueError
    content = session._content_of(data, page)
    runs = []
    for x, y, length in after:
        candidates = [run for run in content.runs if abs(run.baseline[0] - x) < .12
                      and abs(run.baseline[1] - y) < .12 and len(_normalized(run.text)) == length]
        if len(candidates) != 1 or candidates[0] in runs:
            raise pe.EditRefused("Text at the old image position has changed. Its layout cannot be restored safely.")
        runs.append(candidates[0])
    value = " ".join(_normalized(run.text) for run in runs)
    if _hash(value) != step["hash"]:
        raise pe.EditRefused("Text at the old image position has changed. Its layout cannot be restored safely.")
    targets = tuple(target for run in runs for target in run.targets)
    excluded = {index for index, _, _ in targets}
    shifted = []
    for kind, *bounds in objects:
        matches = [obj for obj in content.objects if obj.kind == kind and obj.index not in excluded
                   and max(abs(a - b) for a, b in zip(obj.bbox, bounds)) < .12]
        if len(matches) != 1 or matches[0] in shifted:
            raise pe.EditRefused("Objects at the old image position have moved. Their layout cannot be restored safely.")
        shifted.append(matches[0])
    output = pe.reflow_objects(data, page, content, targets, tuple(shifted), -delta)
    if runs:
        offset = 0
        placements = []
        for x, y, length in before:
            if int(length) != length or length <= 0:
                raise ValueError
            end = offset + int(length)
            placements.append((value[offset:end], x, y))
            offset = end + 1
        if offset != len(value) + 1:
            raise ValueError
        style = default_style(runs[0])
        face, missing, _ = session.catalog.resolve(style.family, style.bold, style.italic, value)
        if face is None or missing:
            raise pe.EditRefused("The wrapped text font is unavailable.")
        output = append_replacement_text(output, page, placements, face, style, runs[0].opacity)
        pe.verify_replacement_text(output, page, placements)
    return output
