"""Local, cancellable Tesseract OCR. No Qt or network dependencies."""
from __future__ import annotations
import csv
from contextlib import closing
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from dataclasses import dataclass
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
from .pdfium_lock import PDFIUM_LOCK
from ..edit.geometry import PageTransform, rects_intersect
from .ocr_layout import OcrWord, bounds, segment_rows


class OcrError(RuntimeError):
    pass


class OcrCancelled(OcrError):
    pass


@dataclass(frozen=True)
class OcrLine:
    page: int
    text: str
    rect: tuple[float, float, float, float]
    size: float
    match: object = None
    words: tuple[OcrWord,...] = ()
    align: str = "left"


def _check(cancel):
    if cancel.is_set():
        raise OcrCancelled('OCR cancelled. No changes applied.')


class Tesseract:
    def __init__(self, executable=None):
        from ..runtime import resource_path
        bundled = resource_path('tesseract/tesseract.exe')
        self.executable = (executable or os.environ.get('N1CEPDF_TESSERACT')
                           or (str(bundled) if bundled.is_file() else None)
                           or shutil.which('tesseract'))
        self.environment = os.environ.copy()
        self.directory = None
        if self.executable and Path(self.executable).resolve() == bundled.resolve():
            # MinGW Tesseract does not reliably decode Unicode environment paths.
            # CreateProcessW accepts the Unicode working directory; model paths
            # and image arguments inside the child remain ASCII.
            self.directory = str(bundled.parent)
            self.environment['TESSDATA_PREFIX'] = 'tessdata'
        if not self.executable:
            raise OcrError('Tesseract not found. Install Tesseract and add it to PATH, or set N1CEPDF_TESSERACT.')

    def _run(self, args, cancel, timeout=120, input_bytes=None):
        _check(cancel)
        try:
            with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as errors:
                if input_bytes is not None:
                    source.write(input_bytes)
                source.seek(0)
                proc = subprocess.Popen([self.executable, *args], stdout=output, stderr=errors,
                                        stdin=source, env=self.environment, cwd=self.directory,
                                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                try:
                    deadline = time.monotonic() + timeout
                    while proc.poll() is None:
                        _check(cancel)
                        if time.monotonic() > deadline:
                            raise OcrError('Tesseract timed out.')
                        cancel.wait(0.05)
                    _check(cancel)
                    output.seek(0)
                    message = output.read().decode('utf-8', errors='replace')
                    if proc.returncode:
                        errors.seek(0)
                        detail = errors.read().decode('utf-8', errors='replace')
                        raise OcrError('Tesseract failed: ' + (message + detail)[-2000:])
                    return message
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
        except OSError as exc:
            raise OcrError(f'Cannot start Tesseract: {exc}') from exc

    def languages(self, cancel):
        return set(self._run(['--list-langs'], cancel, 15).splitlines()[1:])

    def recognize(self, image, language, cancel):
        source = io.BytesIO()
        image.save(source, format='PNG')
        return self._run(['stdin', 'stdout', '-l', language, '--dpi', '300', 'tsv'],
                         cancel, input_bytes=source.getvalue())


def parse_lines(tsv, page, transform, native=()):
    groups = {}
    for row in csv.DictReader(io.StringIO(tsv), delimiter='\t', quoting=csv.QUOTE_NONE):
        if row['level'] != '5' or not row['text'].strip() or float(row['conf']) < 0:
            continue
        x, y, w, h = (float(row[k]) for k in ('left', 'top', 'width', 'height'))
        rect = transform.rect_to_pdf(x, y, w, h)
        if any(rects_intersect(rect, r) for r in native):
            continue
        key = tuple(row[k] for k in ('block_num', 'par_num', 'line_num'))
        groups.setdefault(key, []).append(OcrWord(row['text'],rect,float(row['conf'])))
    result = []
    for words,align in segment_rows(list(groups.values())):
        rect = bounds(words)
        result.append(OcrLine(page,' '.join(w.text for w in words),rect,
                              max(4,(rect[3]-rect[1])/.8),words=tuple(words),align=align))
    return result


def _region_bounds(page, crop):
    regions = []
    for obj in page.get_objects(max_depth=1):
        try:
            if obj.type not in (pdfium_raw.FPDF_PAGEOBJ_IMAGE, pdfium_raw.FPDF_PAGEOBJ_FORM):
                continue
            left, bottom, right, top = obj.get_bounds()
            rect = (max(crop[0], left), max(crop[1], bottom), min(crop[2], right), min(crop[3], top))
            if rect[2] - rect[0] < 12 or rect[3] - rect[1] < 12:
                continue
            # Merge intersecting windows so a word cannot be recognized twice.
            while (overlap := next((box for box in regions if rects_intersect(rect, box)), None)) is not None:
                regions.remove(overlap)
                rect = (min(rect[0], overlap[0]), min(rect[1], overlap[1]),
                        max(rect[2], overlap[2]), max(rect[3], overlap[3]))
            regions.append(rect)
        finally:
            obj.close()
    return sorted(regions, key=lambda rect: (-rect[3], rect[0]))


def _render_region(data, index, crop, region):
    with PDFIUM_LOCK:
        with pdfium.PdfDocument(data) as doc, closing(doc[index]) as page:
            page.set_rotation(0)
            scale = min(300 / 72, 8000 / max(region[2] - region[0], region[3] - region[1]))
            cuts = (region[0] - crop[0], region[1] - crop[1], crop[2] - region[2], crop[3] - region[3])
            bitmap = page.render(scale=scale, crop=cuts)
            try:
                image = bitmap.to_pil().convert("RGB").copy()
            finally:
                bitmap.close()
            return image, PageTransform(region, 0, image.width, image.height)


def recognize_pdf(data, pages, language, cancel, progress=lambda done, total: None,
                  automatic=False, excluded=None, engine=None, hybrid=False):
    """Return all results atomically; cancellation/errors never commit partial pages.

    Automatic mode skips pages with text; manual mode recognizes image text on mixed pages,
    filtering words overlapping native text or previously recognized objects.
    """
    engine = engine or Tesseract()
    missing = set(language.split('+')) - engine.languages(cancel)
    if missing:
        raise OcrError('Missing Tesseract language data: ' + ', '.join(sorted(missing)))
    results = []
    for count, index in enumerate(pages):
        _check(cancel)
        # PDFium is not thread safe. Release its lock before the external OCR process.
        with PDFIUM_LOCK:
            with pdfium.PdfDocument(data) as doc, closing(doc[index]) as page, closing(page.get_textpage()) as textpage:
                has_text = bool(textpage.get_text_range().strip())
                native = [textpage.get_rect(i) for i in range(textpage.count_rects())] if has_text else []
                page.set_rotation(0)
                crop = tuple(page.get_bbox())
                if automatic and has_text:
                    regions = []
                else:
                    regions = _region_bounds(page, crop) if hybrid and has_text else [crop]
        for region in regions:
            _check(cancel)
            image, transform = _render_region(data, index, crop, region)
            try:
                tsv = engine.recognize(image, language, cancel)
                from dataclasses import replace
                from ..edit.font_match import match_font
                lines = parse_lines(tsv, index, transform, native + list((excluded or {}).get(index, [])))
                for line in lines:
                    _check(cancel)
                    x,y,w,h = transform.rect_to_px(line.rect)
                    sample = image.crop((int(x),int(y),max(int(x)+1,int(x+w)),max(int(y)+1,int(y+h))))
                    matched = match_font(sample, line.text, transform._scale[0], cancel=cancel)
                    results.append(replace(line, match=matched))
            finally:
                image.close()
        _check(cancel)
        progress(count + 1, len(pages))
    return results
