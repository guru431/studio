//! Выдача поиска по истории. Состав доступных строк и миниатюр задаёт сервер.
use crate::phrases::compact;
use crate::text::space;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn search_nfc<'py>(rows: &Value<'py>) -> PyResult<Vec<Bound<'py, PyTuple>>> {
    let py = rows.py();
    let unicode = py.import("unicodedata")?;
    let normalized = unicode.getattr("is_normalized")?;
    let normalize = unicode.getattr("normalize")?;
    let mut stale = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let body = row.get_item(7)?;
        if !normalized.call1(("NFC", &body))?.is_truthy()? {
            let mut fields = row.try_iter()?.take(7).collect::<PyResult<Vec<_>>>()?;
            fields.push(normalize.call1(("NFC", body))?);
            stale.push(PyTuple::new(py, fields)?);
        }
    }
    Ok(stale)
}

// Не материализуем курсор. После первого совпадения диалога пропускаем все его
// остальные строки, а первая лишняя запись сообщает о следующей странице.
#[pyfunction]
pub fn search_page<'py>(
    found: &Value<'py>,
    shown: &Bound<'py, PySet>,
    limit: usize,
) -> PyResult<(Vec<Value<'py>>, bool)> {
    let mut page = Vec::new();
    for row in found.try_iter()? {
        let row = row?;
        if row.get_item("section")?.eq("chat")? {
            let item = row.get_item("item")?;
            if shown.contains(&item)? {
                continue;
            }
            shown.add(item)?;
        }
        if page.len() == limit {
            return Ok((page, true));
        }
        page.push(row);
    }
    Ok((page, false))
}

#[pyfunction]
pub fn search_groups<'py>(rows: &Value<'py>, column: &str) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let groups = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        let section = row.get_item("section")?;
        let values = match groups.get_item(&section)? {
            Some(group) => group.cast_into::<PyList>()?,
            None => {
                let group = PyList::empty(py);
                groups.set_item(section, &group)?;
                group
            }
        };
        values.append(row.get_item(column)?)?;
    }
    Ok(groups)
}

fn title(section: &str, value: Option<&str>, maximum: usize) -> String {
    let text = compact(value.unwrap_or_default());
    if text.is_empty() && section == "chat" {
        return "Новый диалог".to_owned();
    }
    if let Some((i, _)) = text.char_indices().nth(maximum) {
        return format!("{}…", text[..i].trim_end_matches(space));
    }
    text
}

#[pyfunction]
pub fn search_items<'py>(
    page: &Value<'py>,
    details: &Value<'py>,
    snippets: &Dict<'py>,
    maximum: usize,
) -> PyResult<Vec<Dict<'py>>> {
    let py = page.py();
    let mut items = Vec::new();
    for row in page.try_iter()? {
        let row = row?;
        let doc = row.get_item("doc")?;
        let meta = details.get_item(&doc)?;
        let section = row.get_item("section")?;
        let section = section.extract::<&str>()?;
        let id = row.get_item("item")?;
        let id = id.extract::<&str>()?;
        let href = if section == "chat" {
            let message = meta.call_method1("get", ("message",))?;
            if message.is_truthy()? {
                format!("chat/{id}?m={}", message.str()?)
            } else {
                format!("chat/{id}")
            }
        } else {
            format!("{section}?id={id}")
        };
        let heading = title(section, meta.get_item("title")?.extract()?, maximum);
        let item = obj!(py, "section"=>section,"id"=>id,"part"=>row.get_item("part")?,
            "title"=>heading,"snippet"=>snippets.call_method1("get",(doc,""))?,
            "model"=>row.get_item("model")?,"created"=>row.get_item("created")?,
            "href"=>href,"attachment"=>meta.call_method1("get",("attachment",))?);
        let thumbnail = meta.call_method1("get", ("thumbnail",))?;
        if thumbnail.is_truthy()? {
            item.set_item("thumbnail_id", thumbnail)?;
        }
        items.push(item);
    }
    Ok(items)
}
