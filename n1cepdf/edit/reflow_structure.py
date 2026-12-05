"""Migrate page marked-content references when verified native objects move."""
from __future__ import annotations

import ctypes
import io
from collections import Counter

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as raw

from ..core.pdfium_lock import locked
from . import pdfium_edit as pe
from .flow_annotations import page_marked_ids


@locked
def marked_objects(data, page_index):
    result = Counter()
    with pdfium.PdfDocument(data) as doc, pe._open_page(doc, page_index) as (_, _, objects):
        for obj in objects:
            for i in range(raw.FPDFPageObj_CountMarks(obj)):
                value = ctypes.c_int()
                if raw.FPDFPageObjMark_GetParamIntValue(raw.FPDFPageObj_GetMark(obj, i), b"MCID", value):
                    result[value.value] += 1
    return result


@locked
def replacement_marker(data, run):
    with pikepdf.open(io.BytesIO(data)) as pdf:
        if "/StructParents" not in pdf.pages[run.page].obj:
            return None
    return marker_for_run(run, object_markers(data, run.page))


@locked
def object_markers(data, page):
    values = []
    with pdfium.PdfDocument(data) as doc, pe._open_page(doc, page) as (_, _, objects):
        for obj in objects:
            ids = []
            for i in range(raw.FPDFPageObj_CountMarks(obj)):
                value = ctypes.c_int()
                if raw.FPDFPageObjMark_GetParamIntValue(raw.FPDFPageObj_GetMark(obj, i), b"MCID", value):
                    ids.append(value.value)
            values.append(tuple(ids))
    return values


def marker_for_run(run, markers):
    targets = {index for index, _, _ in run.targets}
    values = [markers[index] for index in targets]
    if all(not ids for ids in values):
        return None
    unique = set(values)
    if len(unique) != 1 or len(values[0]) != 1:
        raise pe.EditRefused(f"Page {run.page + 1}: the paragraph crosses incompatible structure tags.")
    return values[0][0], len(targets)


def _snapshot(pdf):
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def plan_mark_migration(pdf, position, result, destinations, replacement=None):
    """Prove that no native marked object disappeared before updating its structure."""
    page = pdf.pages[position]
    if "/StructParents" not in page.obj:
        return None
    expected = page_marked_ids(page)
    if not expected:
        return None
    before = marked_objects(_snapshot(pdf), position)
    offsets = (0, *destinations)
    after = {i: marked_objects(result, position + i) for i in offsets}
    total = sum(after.values(), Counter())
    replacements = (replacement,) if replacement and isinstance(replacement[0], int) else replacement or ()
    for marker, removed in replacements:
        if marker not in expected or before.get(marker, 0) < removed or total.get(marker, 0) < before[marker] - removed:
            raise pe.EditRefused(f"Page {position + 1}: the replacement has no verified structure tag.")
        before.pop(marker, None)
        total.pop(marker, None)
    if total != before:
        raise pe.EditRefused(f"Page {position + 1}: the edit would change tagged content without a verified tag mapping.")
    with pikepdf.open(io.BytesIO(result)) as updated:
        marked_after = {offset: page_marked_ids(updated.pages[position + offset]) for offset in offsets}
    # An empty BDC/EMC pair can be omitted by PDFium. Keep its structure
    # association on the original page and recreate the marker if needed.
    empty = expected - set().union(*(set(counts) for counts in after.values()))
    if set().union(*marked_after.values()) - expected:
        raise pe.EditRefused(f"Page {position + 1}: new marked content has no structure mapping.")
    distribution = {i: set(counts) | marked_after[i] for i, counts in after.items()}
    missing = empty - set().union(*marked_after.values())
    distribution[0].update(missing)
    if not any(distribution[i] for i in destinations) and not missing:
        return None
    return distribution, missing


def apply_mark_migration(pdf, position, plan):
    if plan is None:
        return []
    distribution, empty = plan
    source = pdf.pages[position]
    root = pdf.Root.get("/StructTreeRoot")
    tree = root.get("/ParentTree") if root is not None else None
    # Flat number trees can be updated without disturbing branch limits.
    if not isinstance(tree, pikepdf.Dictionary) or "/Kids" in tree:
        raise pe.EditRefused(f"Page {position + 1}: this ParentTree layout cannot be migrated safely.")
    nums = list(tree.get("/Nums", ()))
    if len(nums) % 2:
        raise pe.EditRefused("The ParentTree number array is malformed.")
    entries = dict(zip(nums[::2], nums[1::2], strict=True))
    source_key = int(source.obj.StructParents)
    owners = entries.get(source_key)
    wanted = set().union(*distribution.values())
    if not isinstance(owners, pikepdf.Array) or any(i < 0 or i >= len(owners) or
                                                   not isinstance(owners[i], pikepdf.Dictionary) for i in wanted):
        raise pe.EditRefused(f"Page {position + 1}: marked content has no verified ParentTree owner.")
    changes = []
    next_key = max(max(entries, default=-1) + 1, int(root.get("/ParentTreeNextKey", 0)))
    for offset, ids in distribution.items():
        if offset and not ids:
            continue
        values = pikepdf.Array(owners[i] if i in ids else None for i in range(len(owners)))
        if offset:
            target = pdf.pages[position + offset].obj
            if "/StructParents" in target:
                raise pe.EditRefused("The continuation already owns marked content.")
            changes.append((target, "/StructParents", None, next_key))
            entries[next_key] = values
            next_key += 1
        else:
            entries[source_key] = values
    by_owner = {}
    for mcid in sorted(wanted):
        offsets = [offset for offset, ids in distribution.items() if mcid in ids]
        if offsets == [0]:
            continue
        owner = owners[mcid]
        if not owner.is_indirect:
            raise pe.EditRefused("A direct structure owner cannot be migrated.")
        by_owner.setdefault(owner.objgen, (owner, {}))[1][mcid] = offsets
    for owner, remap in by_owner.values():
        previous = owner.get("/K")
        is_array = isinstance(previous, pikepdf.Array)
        kids = list(previous) if is_array else [previous]
        replacement, found = [], set()
        for kid in kids:
            owner_page = owner.get("/Pg")
            number = (kid if isinstance(kid, int) and isinstance(owner_page, pikepdf.Dictionary)
                      and owner_page.objgen == source.obj.objgen else None)
            if isinstance(kid, pikepdf.Dictionary) and kid.get("/Type") == "/MCR" and "/Stm" not in kid:
                old_page = kid.get("/Pg", owner.get("/Pg"))
                if isinstance(old_page, pikepdf.Dictionary) and old_page.objgen == source.obj.objgen:
                    number = kid.get("/MCID")
            if number not in remap:
                replacement.append(kid)
                continue
            if number in found:
                raise pe.EditRefused("A marked-content reference is ambiguous.")
            found.add(number)
            replacement.extend(pikepdf.Dictionary(Type=pikepdf.Name.MCR,
                               Pg=pdf.pages[position + offset].obj, MCID=number) for offset in remap[number])
        if found != set(remap):
            raise pe.EditRefused("A structure owner has no matching marked-content reference.")
        changes.append((owner, "/K", previous,
                        pikepdf.Array(replacement) if is_array or len(replacement) != 1 else replacement[0]))
    changes.extend(((tree, "/Nums", tree.get("/Nums"),
                     pikepdf.Array(item for key in sorted(entries) for item in (key, entries[key]))),
                    (root, "/ParentTreeNextKey", root.get("/ParentTreeNextKey"), next_key)))
    if empty:
        markers = b"".join(f"/Span <</MCID {i}>> BDC EMC\n".encode() for i in sorted(empty))
        existing = source.obj.get("/Contents")
        streams = list(existing) if isinstance(existing, pikepdf.Array) else [existing] if existing is not None else []
        changes.append((source.obj, "/Contents", existing, pikepdf.Array([*streams, pdf.make_stream(markers)])))
    for obj, key, _, value in changes:
        obj[key] = value
    return changes
