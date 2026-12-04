"""Persistent image wrapping metadata scoped to individual page occurrences."""
from __future__ import annotations

from dataclasses import dataclass
import json

import pikepdf

from .undo import Command

_KEY = "/N1ceImageLayouts"


@dataclass(frozen=True)
class ImageAnchor:
    bounds: tuple[float, float, float, float]
    mode: str
    fingerprint: str
    recovery: str = ""


def anchors_on(page):
    records = []
    for entry in page.obj.get(_KEY, ()):
        try:
            coords = tuple(float(value) for value in entry.Rect)
            mode, fingerprint = str(entry.Mode), str(entry.Fingerprint)
            recovery = str(entry.get("/Recovery", ""))
            if len(coords) == 4 and len(fingerprint) == 64:
                records.append(ImageAnchor(coords, mode, fingerprint, recovery if len(recovery) <= 250_000 else ""))
        except (AttributeError, ValueError, TypeError):
            continue
    return tuple(records)


def find_anchor(page, info, fingerprint, image_count):
    candidates = [anchor for anchor in anchors_on(page) if anchor.fingerprint == fingerprint]
    aligned = [anchor for anchor in candidates
               if max(abs(a - b) for a, b in zip(anchor.bounds, info.bbox)) < .2]
    if len(aligned) == 1:
        return aligned[0]
    if image_count == 1 and len(candidates) == 1:
        return candidates[0]
    return None


class UpdateImageAnchor(Command):
    text = "Remember image wrapping"

    def __init__(self, session, key, before, after):
        self.session, self.key, self.before, self.after = session, key, before, after
        self.previous = None

    def do(self):
        doc = self.session.doc
        page = doc.pdf.pages[doc.index_of_key(self.key)]
        self.previous = page.obj.get(_KEY)
        values = [anchor for anchor in anchors_on(page) if anchor != self.before]
        if self.after is not None:
            values.append(self.after)
        page.obj[_KEY] = pikepdf.Array([pikepdf.Dictionary(
            Rect=list(a.bounds), Mode=pikepdf.String(a.mode), Fingerprint=pikepdf.String(a.fingerprint),
            Recovery=pikepdf.String(a.recovery))
            for a in values])

    def undo(self):
        doc = self.session.doc
        page = doc.pdf.pages[doc.index_of_key(self.key)]
        if self.previous is None:
            del page.obj[_KEY]
        else:
            page.obj[_KEY] = self.previous


def pack_recovery(steps):
    value = json.dumps(steps, separators=(",", ":"))
    return value if steps and len(value) <= 250_000 else ""
