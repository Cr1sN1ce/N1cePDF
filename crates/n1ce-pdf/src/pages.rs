//! Operations on physical PDF pages. Existing page dictionaries retain their object IDs.
use crate::{PdfError, Result};
use lopdf::{Dictionary, Document, Object, ObjectId, dictionary};
use std::collections::HashSet;

#[derive(Clone, Copy, Debug)]
pub enum PhysicalPageEdit {
    SetCheckbox { widget: ObjectId, checked: bool },
    RotateClockwise,
    InsertBlankAfter,
    Duplicate,
    MoveEarlier,
    MoveLater,
    Delete,
    Extract,
    InsertPdfAfter,
}

fn invalid(reason: impl Into<String>) -> PdfError {
    PdfError::InvalidInput(reason.into())
}
impl From<lopdf::Error> for PdfError {
    fn from(error: lopdf::Error) -> Self {
        invalid(error.to_string())
    }
}

fn lookup<'a>(doc: &'a Document, id: ObjectId, key: &[u8]) -> Result<Option<&'a Object>> {
    let mut path = HashSet::new();
    let mut current = id;
    loop {
        if !path.insert(current) {
            return Err(invalid("Cycle in PDF page tree"));
        }
        let dict = doc.get_dictionary(current)?;
        if let Ok(value) = dict.get(key) {
            return Ok(Some(value));
        }
        match dict.get(b"Parent") {
            Ok(parent) => current = parent.as_reference()?,
            Err(_) => return Ok(None),
        }
    }
}

fn editable(bytes: &[u8]) -> Result<Document> {
    let mut doc = Document::load_mem(bytes)?;
    if doc.is_encrypted() || doc.encryption_state.is_some() {
        return Err(invalid(
            "Encrypted PDF: changing its page tree requires an explicit decrypted copy",
        ));
    }
    for reference in doc.traverse_objects(|_| {}) {
        if !doc.has_object(reference) {
            return Err(invalid(format!(
                "PDF references missing object {} {}",
                reference.0, reference.1
            )));
        }
    }
    for obj in doc.objects.values() {
        if let Ok(d) = obj.as_dict() {
            if d.has(b"ByteRange") && d.has(b"Contents") {
                return Err(invalid(
                    "Signed PDF: rewriting this file would invalidate a digital signature",
                ));
            }
            if [b"F".as_slice(), b"UF"].iter().any(|key| {
                d.get(key)
                    .and_then(lopdf::decode_text_string)
                    .is_ok_and(|s| s == crate::PROJECT_ATTACHMENT)
            }) {
                return Err(invalid(
                    "This PDF contains an editable N1cePDF project. Physical page changes would invalidate its embedded layout.",
                ));
            }
        }
    }
    Ok(doc)
}

fn materialize_pages(doc: &mut Document, pages: &[ObjectId], root: ObjectId) -> Result<()> {
    for &id in pages {
        for key in [b"MediaBox".as_slice(), b"CropBox", b"Rotate", b"Resources"] {
            if !doc.get_dictionary(id)?.has(key)
                && let Some(value) = lookup(doc, id, key)?.cloned()
            {
                doc.get_dictionary_mut(id)?.set(key, value);
            }
        }
        doc.get_dictionary_mut(id)?.set("Parent", root);
    }
    Ok(())
}

fn has_widgets(doc: &Document, id: ObjectId) -> Result<bool> {
    let Ok(annots) = doc.get_dictionary(id)?.get(b"Annots") else {
        return Ok(false);
    };
    for annot in doc.dereference(annots)?.1.as_array()? {
        let d = doc.dereference(annot)?.1.as_dict()?;
        if d.get(b"Subtype").and_then(Object::as_name)? == b"Widget" {
            return Ok(true);
        }
    }
    Ok(false)
}

fn imported_pages(doc: &mut Document, root: ObjectId, bytes: &[u8]) -> Result<Vec<ObjectId>> {
    let mut other = editable(bytes)?;
    // Global dictionaries (forms, named destinations and tags) cannot simply be grafted.
    for (key, _) in other.catalog()?.iter() {
        if ![
            b"Type".as_slice(),
            b"Pages",
            b"Version",
            b"Metadata",
            b"ViewerPreferences",
            b"PageMode",
            b"PageLayout",
            b"Lang",
        ]
        .contains(&key.as_slice())
        {
            return Err(invalid(format!(
                "Inserted PDF has a document-level /{} requiring a catalog merge",
                String::from_utf8_lossy(key)
            )));
        }
    }
    other.renumber_objects_with(
        doc.max_id
            .checked_add(1)
            .ok_or_else(|| invalid("PDF object ID limit"))?,
    );
    let pages: Vec<_> = other.page_iter().collect();
    if pages.is_empty() {
        return Err(invalid("Inserted PDF has no pages"));
    }
    for &id in &pages {
        if other.get_dictionary(id)?.has(b"StructParents") || has_widgets(&other, id)? {
            return Err(invalid(
                "Inserted page contains a structure parent or form field requiring its original catalog",
            ));
        }
    }
    materialize_pages(&mut other, &pages, root)?;
    doc.max_id = other.max_id;
    doc.objects.append(&mut other.objects);
    Ok(pages)
}

pub fn edit_physical_page(
    bytes: &[u8],
    page: usize,
    edit: PhysicalPageEdit,
    additional: Option<&[u8]>,
) -> Result<Vec<u8>> {
    let mut doc = editable(bytes)?;
    let mut pages: Vec<_> = doc.page_iter().collect();
    let id = *pages
        .get(page)
        .ok_or_else(|| invalid("Selected page no longer exists"))?;
    if let PhysicalPageEdit::SetCheckbox { widget, checked } = edit {
        return crate::checkboxes::fill(bytes, doc, id, widget, checked);
    }
    let root = doc.catalog()?.get(b"Pages")?.as_reference()?;
    if matches!(edit, PhysicalPageEdit::RotateClockwise) {
        let old = lookup(&doc, id, b"Rotate")?
            .map(|v| doc.dereference(v)?.1.as_i64())
            .transpose()?
            .unwrap_or(0);
        if old % 90 != 0 {
            return Err(invalid("The page contains an invalid rotation"));
        }
        let angle = (old.rem_euclid(360) + 90) % 360;
        let mut incremental = lopdf::IncrementalDocument::create_from(bytes.to_vec(), doc);
        incremental.opt_clone_object_to_new_document(id)?;
        incremental
            .new_document
            .get_dictionary_mut(id)?
            .set("Rotate", angle);
        let mut output = Vec::new();
        incremental.save_to(&mut output)?;
        let reopened = Document::load_mem(&output)?;
        if reopened.page_iter().collect::<Vec<_>>() != pages
            || reopened.get_dictionary(id)?.get(b"Rotate")?.as_i64()? != angle
        {
            return Err(invalid("The rotated page failed validation after saving"));
        }
        return Ok(output);
    } else {
        if doc.catalog()?.has(b"PageLabels") {
            return Err(invalid(
                "This PDF has page label ranges that require remapping",
            ));
        }
        materialize_pages(&mut doc, &pages, root)?;
        let mut removed = Vec::new();
        match edit {
            PhysicalPageEdit::RotateClockwise | PhysicalPageEdit::SetCheckbox { .. } => {
                unreachable!()
            }
            PhysicalPageEdit::InsertBlankAfter => {
                let mut d =
                    dictionary! {"Type"=>"Page","Parent"=>root,"Resources"=>Dictionary::new()};
                for key in [b"MediaBox".as_slice(), b"CropBox", b"Rotate", b"UserUnit"] {
                    if let Ok(v) = doc.get_dictionary(id)?.get(key) {
                        d.set(key, v.clone());
                    }
                }
                pages.insert(page + 1, doc.add_object(d));
            }
            PhysicalPageEdit::MoveEarlier | PhysicalPageEdit::MoveLater => {
                if doc.catalog()?.has(b"StructTreeRoot") {
                    return Err(invalid(
                        "Tagged PDF: moving physical pages also requires reordering the logical reading tree",
                    ));
                }
                let to = if matches!(edit, PhysicalPageEdit::MoveEarlier) {
                    page.checked_sub(1)
                } else {
                    page.checked_add(1).filter(|n| *n < pages.len())
                };
                pages.swap(
                    page,
                    to.ok_or_else(|| invalid("Page is already at this edge"))?,
                );
            }
            PhysicalPageEdit::Duplicate => {
                let d = doc.get_dictionary(id)?;
                if [b"Annots".as_slice(), b"StructParents", b"B", b"AA"]
                    .iter()
                    .any(|k| d.has(k))
                {
                    return Err(invalid(format!(
                        "Page {} contains annotations, tags or page-specific actions requiring independent copies",
                        page + 1
                    )));
                }
                pages.insert(page + 1, doc.add_object(d.clone()));
            }
            PhysicalPageEdit::Delete => {
                if pages.len() == 1 {
                    return Err(invalid("At least one page must remain"));
                }
                removed.push(pages.remove(page));
            }
            PhysicalPageEdit::Extract => {
                removed.extend(pages.iter().filter(|p| **p != id).copied());
                pages = vec![id];
            }
            PhysicalPageEdit::InsertPdfAfter => {
                let extra = imported_pages(
                    &mut doc,
                    root,
                    additional.ok_or_else(|| invalid("Choose a PDF to insert"))?,
                )?;
                pages.splice(page + 1..page + 1, extra);
            }
        }
        for &p in &removed {
            if doc.get_dictionary(p)?.has(b"StructParents") || has_widgets(&doc, p)? {
                return Err(invalid(format!(
                    "Removed page object {} has structure parents or form widgets linked to the catalog",
                    p.0
                )));
            }
        }
        let tree = doc.get_dictionary_mut(root)?;
        tree.set("Count", pages.len() as i64);
        tree.set(
            "Kids",
            Object::Array(pages.iter().copied().map(Object::Reference).collect()),
        );
        doc.prune_objects();
        if removed.iter().any(|p| doc.objects.contains_key(p)) {
            return Err(invalid(
                "A destination, annotation or structure element still references a removed page",
            ));
        }
    }
    let mut output = Vec::new();
    doc.save_to(&mut output)?;
    let reopened = Document::load_mem(&output)?;
    if reopened.page_iter().collect::<Vec<_>>() != pages {
        return Err(invalid("Saved PDF page tree failed validation"));
    }
    Ok(output)
}
