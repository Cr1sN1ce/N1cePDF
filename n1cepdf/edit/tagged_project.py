"""Portable, versioned drafts for the source-preserving PDF workspace."""
import base64
import binascii
import hashlib
import json
import os
import tempfile

from .pdfium_edit import EditRefused
from .tagged_sections import tagged_document

SUFFIX = ".n1cepdf"
_MAX_BYTES = 192 * 1024 * 1024


def _signature(section):
    return hashlib.sha256(json.dumps(
        [(p.source.page, p.marker, p.cell, p.text) for p in section.paragraphs],
        ensure_ascii=False).encode("utf-8")).hexdigest()


def save_project(path, section, draft):
    value = {"version": 1, "source": base64.b64encode(section.source).decode("ascii"),
             "page": section.page, "index": _signature(section), "draft": draft}
    payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > _MAX_BYTES:
        raise EditRefused("This editing project exceeds the supported file size.")
    fd, temp = tempfile.mkstemp(prefix=".n1cepdf-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def open_project(path, cancel):
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError
        value = json.loads(raw)
        if value["version"] != 1 or type(value["page"]) is not int or value["page"] < 0:
            raise ValueError
        source = base64.b64decode(value["source"], validate=True)
        section = tagged_document(source, value["page"], cancel)
        if cancel.is_set():
            return None
        if section is None or _signature(section) != value["index"]:
            raise ValueError
        draft = value["draft"]
        if not isinstance(draft["blocks"], list) or type(draft["cursor"]) is not int:
            raise ValueError
        for tag, fragments in draft["blocks"]:
            if type(tag) is not int or not 1 <= tag <= len(section.paragraphs):
                raise ValueError
            for index, text, data in fragments:
                if type(index) is not int or not 1 <= index <= len(section.paragraphs):
                    raise ValueError
                if not isinstance(text, str) or (data is not None and not isinstance(data, str)):
                    raise ValueError
        return section, draft
    except (ValueError, TypeError, KeyError, binascii.Error, RecursionError) as exc:
        raise EditRefused("The editing project is damaged or uses an unsupported format.") from exc
