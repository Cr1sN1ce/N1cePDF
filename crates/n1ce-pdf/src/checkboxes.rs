//! Change an AcroForm checkbox by selecting its existing appearance streams.
use crate::{PdfError, Result};
use lopdf::{Dictionary, Document, IncrementalDocument, Object, ObjectId};

#[derive(Debug)]
pub struct SourceCheckbox {
    pub widget: ObjectId,
    pub label: String,
    pub checked: bool,
}

#[derive(Default, Debug)]
pub struct PageFields {
    pub checkboxes: Vec<SourceCheckbox>,
    pub restrictions: Vec<String>,
}

fn invalid(message: &str) -> PdfError {
    PdfError::InvalidInput(message.into())
}

fn entries<'a>(doc: &'a Document, dict: &'a Dictionary, key: &[u8]) -> Result<&'a [Object]> {
    Ok(doc.dereference(dict.get(key)?)?.1.as_array()?)
}

struct Checkbox {
    field: ObjectId,
    widgets: Vec<ObjectId>,
    on: Vec<u8>,
    checked: bool,
    label: String,
}

fn checkbox(doc: &Document, form: &Dictionary, widget: ObjectId) -> Result<Checkbox> {
    let annotation = doc.get_dictionary(widget)?;
    let field_id = if annotation.has(b"Parent") {
        annotation.get(b"Parent")?.as_reference()?
    } else {
        widget
    };
    let field = doc.get_dictionary(field_id)?;
    if !entries(doc, form, b"Fields")?.contains(&Object::Reference(field_id)) {
        return Err(invalid(
            "Поле во вложенной группе требует обработки унаследованных свойств.",
        ));
    }
    if field.get(b"FT")?.as_name()? != b"Btn" {
        return Err(invalid("В этой версии доступно изменение флажков."));
    }
    let flags = field
        .get(b"Ff")
        .ok()
        .map(Object::as_i64)
        .transpose()?
        .unwrap_or(0);
    if flags & (1 | (1 << 15) | (1 << 16)) != 0 {
        return Err(invalid(
            "Поле защищено от записи или является переключателем либо кнопкой.",
        ));
    }
    if field.has(b"AA")
        || field.has(b"Opt")
        || form.has(b"XFA")
        || (form.has(b"CO") && !entries(doc, form, b"CO")?.is_empty())
    {
        return Err(invalid(
            "Значение зависит от сценария, вычисления, XFA или отдельного экспортного значения.",
        ));
    }
    let widgets = if field.has(b"Kids") {
        entries(doc, field, b"Kids")?
            .iter()
            .map(Object::as_reference)
            .collect::<lopdf::Result<Vec<_>>>()?
    } else {
        vec![field_id]
    };
    if !widgets.contains(&widget) {
        return Err(invalid("Нарушена связь поля с виджетом."));
    }
    let mut on_name = None;
    let value = field
        .get(b"V")
        .ok()
        .map(Object::as_name)
        .transpose()?
        .unwrap_or(b"Off");
    for &id in &widgets {
        let w = doc.get_dictionary(id)?;
        let flags = w
            .get(b"F")
            .ok()
            .map(Object::as_i64)
            .transpose()?
            .unwrap_or(0);
        if flags & (1 | 2 | 32 | 64 | 512) != 0 {
            return Err(invalid(
                "Виджет скрыт или его содержимое защищено от изменения.",
            ));
        }
        if w.get(b"Subtype")?.as_name()? != b"Widget"
            || w.has(b"AA")
            || w.has(b"A")
            || (id != field_id
                && (w.get(b"Parent")?.as_reference()? != field_id
                    || [b"V".as_slice(), b"FT", b"Ff", b"T", b"Kids"]
                        .iter()
                        .any(|k| w.has(k))))
        {
            return Err(invalid(
                "Связанный виджет имеет собственные действия или свойства поля.",
            ));
        }
        let ap = doc.dereference(w.get(b"AP")?)?.1.as_dict()?;
        let states = doc.dereference(ap.get(b"N")?)?.1.as_dict()?;
        if states.len() != 2 || !states.has(b"Off") || !states.has(value) {
            return Err(invalid(
                "Нет однозначной пары отображений включённого и снятого флажка.",
            ));
        }
        for (name, object) in states {
            doc.dereference(object)?.1.as_stream()?;
            if name != b"Off" {
                if on_name.as_ref().is_some_and(|old| old != name) {
                    return Err(invalid("Связанные виджеты используют разные состояния."));
                }
                on_name = Some(name.clone());
            }
        }
        if w.get(b"AS")
            .ok()
            .map(Object::as_name)
            .transpose()?
            .unwrap_or(b"Off")
            != value
        {
            return Err(invalid("Отображение виджета и значение поля расходятся."));
        }
    }
    Ok(Checkbox {
        field: field_id,
        widgets,
        on: on_name.ok_or_else(|| invalid("Не найдено активное состояние."))?,
        checked: value != b"Off",
        label: lopdf::decode_text_string(field.get(b"T")?)?,
    })
}

fn form(doc: &Document) -> Result<&Dictionary> {
    Ok(doc
        .dereference(doc.catalog()?.get(b"AcroForm")?)?
        .1
        .as_dict()?)
}

fn widgets_on(doc: &Document, page: ObjectId) -> Result<Vec<ObjectId>> {
    let p = doc.get_dictionary(page)?;
    if !p.has(b"Annots") {
        return Ok(Vec::new());
    }
    let mut result = Vec::new();
    for a in entries(doc, p, b"Annots")? {
        let (_, o) = doc.dereference(a)?;
        if o.as_dict()?.get(b"Subtype")?.as_name()? == b"Widget" {
            result.push(a.as_reference()?);
        }
    }
    Ok(result)
}

pub fn page_fields(bytes: &[u8], page: usize) -> Result<PageFields> {
    let doc = Document::load_mem(bytes)?;
    let id = doc
        .page_iter()
        .nth(page)
        .ok_or_else(|| invalid("Страница не найдена."))?;
    let mut fields = PageFields::default();
    for widget in widgets_on(&doc, id)? {
        match form(&doc).and_then(|f| checkbox(&doc, f, widget)) {
            Ok(c) => fields.checkboxes.push(SourceCheckbox {
                widget,
                label: c.label,
                checked: c.checked,
            }),
            Err(e) => fields.restrictions.push(format!(
                "Страница {}, объект {} {}: {e}",
                page + 1,
                widget.0,
                widget.1
            )),
        }
    }
    Ok(fields)
}

pub(super) fn fill(
    bytes: &[u8],
    doc: Document,
    page: ObjectId,
    widget: ObjectId,
    checked: bool,
) -> Result<Vec<u8>> {
    if !widgets_on(&doc, page)?.contains(&widget) {
        return Err(invalid("Виджет отсутствует на выбранной странице."));
    }
    let field = checkbox(&doc, form(&doc)?, widget)?;
    let value = Object::Name(if checked { field.on } else { b"Off".to_vec() });
    let mut edit = IncrementalDocument::create_from(bytes.to_vec(), doc);
    edit.opt_clone_object_to_new_document(field.field)?;
    edit.new_document
        .get_dictionary_mut(field.field)?
        .set("V", value.clone());
    for id in field.widgets {
        edit.opt_clone_object_to_new_document(id)?;
        edit.new_document
            .get_dictionary_mut(id)?
            .set("AS", value.clone());
    }
    let mut output = Vec::new();
    edit.save_to(&mut output)?;
    let reopened = Document::load_mem(&output)?;
    if checkbox(&reopened, form(&reopened)?, widget)?.checked != checked {
        return Err(invalid(
            "Не удалось подтвердить значение поля после сохранения.",
        ));
    }
    Ok(output)
}
