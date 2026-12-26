//! Снимки ссылок, сравнение публикаций и известные в текущем диалоге адреса.
use crate::binary::base64_text;
use crate::publication::share_inventory;
use crate::web::{result_links, web_links};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Page<'py> = (List<'py>, Value<'py>, usize, usize);

#[pyfunction]
pub fn conversation_links<'py>(
    messages: &Value<'py>,
    documents: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = messages.py();
    let known = PyDict::new(py);
    let include = |text: Value<'py>| -> PyResult<()> {
        if text.is_truthy()? {
            known.update(web_links(py, text.extract()?, None)?.as_mapping())?;
        }
        Ok(())
    };
    let loads = py.import("json")?.getattr("loads")?;
    for row in messages.try_iter()? {
        let row = row?;
        if row.get_item("role")?.eq("user")? {
            include(row.get_item("content")?)?;
        }
        let raw = row.get_item("tools")?;
        if raw.is_truthy()? {
            for step in loads.call1((raw,))?.try_iter()? {
                let results = step?.call_method1("get", ("results",))?;
                if results.is_truthy()? {
                    known.update(result_links(py, &results)?.as_mapping())?;
                }
            }
        }
    }
    for row in documents.try_iter()? {
        include(row?.get_item("text")?)?;
    }
    Ok(known)
}

#[pyfunction]
pub fn share_card<'py>(
    row: &Value<'py>,
    url: &Value<'py>,
    published: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(row.py(),"enabled"=>true,"url"=>url,"published"=>published);
    for key in ["created", "expires", "views", "viewed", "fails"] {
        out.set_item(key, row.get_item(key)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn share_encoded<'py>(
    snapshot: &Dict<'py>,
    maximum: usize,
    count: usize,
) -> PyResult<Option<Value<'py>>> {
    let py = snapshot.py();
    let kwargs = obj!(py, "ensure_ascii"=>false,"separators"=>(",",":"));
    let raw = py
        .import("json")?
        .call_method("dumps", (snapshot,), Some(&kwargs))?;
    let size = raw.extract::<&str>()?.len();
    Ok((size <= maximum && snapshot.as_any().get_item("messages")?.len()? <= count).then_some(raw))
}

#[pyfunction]
pub fn share_comparison<'py>(
    previous: &Value<'py>,
    snapshot: &Value<'py>,
    version: &Value<'py>,
    transcript: bool,
) -> PyResult<Dict<'py>> {
    let py = previous.py();
    let out = obj!(py,"published"=>share_inventory(previous)?,"proposed"=>share_inventory(snapshot)?,"version"=>version);
    if transcript {
        let segments = |v: &Value<'py>| -> PyResult<List<'py>> {
            Ok(v.get_item("item")?.get_item("segments")?.cast_into()?)
        };
        let old = segments(previous)?;
        let new = segments(snapshot)?;
        let changes = PyList::empty(py);
        for i in 0..old.len().max(new.len()) {
            let item = |v: &List<'py>| {
                if i < v.len() {
                    v.get_item(i)
                } else {
                    Ok(py.None().into_bound(py))
                }
            };
            let before = item(&old)?;
            let after = item(&new)?;
            if !before.eq(&after)? {
                changes.append(obj!(py,"before"=>before,"after"=>after))?;
            }
        }
        out.set_item("changes", changes)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn share_history_page<'py>(
    data: &Dict<'py>,
    before: &Value<'py>,
    size: usize,
    count: usize,
) -> PyResult<Option<Page<'py>>> {
    let Some(items) = data
        .get_item("items")?
        .and_then(|v| v.cast_into::<PyList>().ok())
    else {
        return Ok(None);
    };
    let Some(start) = data
        .get_item("start")?
        .filter(|v| v.is_exact_instance_of::<PyInt>())
    else {
        return Ok(None);
    };
    if start.lt(0)? || !before.is_none() && start.ge(before)? {
        return Ok(None);
    }
    let added = data
        .py()
        .import("json")?
        .call_method1("dumps", (&items,))?
        .len()?;
    let n = items.len();
    Ok(Some((items, start, size + added, count + n)))
}

#[pyfunction]
pub fn share_history_image<'py>(
    image: &Dict<'py>,
    raw: &Value<'py>,
    mime: &str,
    size: usize,
    maximum: usize,
) -> PyResult<usize> {
    let encoded = base64_text(raw)?;
    let needed = size.saturating_add(encoded.len()).saturating_add(64);
    if needed > maximum {
        return Ok(size);
    }
    image.del_item("missing")?;
    image.set_item("mime", mime)?;
    image.set_item("data", encoded)?;
    Ok(needed)
}

#[pyfunction]
pub fn shared_speech<'py>(
    rows: &List<'py>,
    terminal: &Value<'py>,
    uid: &Value<'py>,
    media: &Value<'py>,
) -> PyResult<Option<List<'py>>> {
    for row in rows {
        if !terminal.contains(row.get_item("state")?)? {
            return Ok(None);
        }
    }
    let out = PyList::empty(rows.py());
    for row in rows {
        if !row.get_item("state")?.eq("done")? {
            continue;
        }
        let shown = media.call1((uid, row.get_item("media_id")?))?;
        if !shown.is_truthy()? {
            continue;
        }
        let voice = row.get_item("voice_name")?;
        out.append(obj!(rows.py(),"text"=>row.get_item("text")?,"voice"=>if voice.is_truthy()?{voice}else{row.get_item("voice")?},
            "duration"=>row.get_item("duration")?,"file"=>shown))?;
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn shared_item<'py>(
    item: &Dict<'py>,
    title: &Value<'py>,
    placeholder: &Value<'py>,
    extra: &Value<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let py = item.py();
    let files = PyList::empty(py);
    if let Some(file) = item.get_item("file")? {
        files.append(file.get_item("file")?)?;
    } else if let Some(records) = item.get_item("records")? {
        for record in records.try_iter()? {
            files.append(record?.get_item("file")?.get_item("file")?)?;
        }
    }
    if extra.is_truthy()? {
        item.set_item("attachments", PyList::new(py, [extra])?)?;
        files.append(extra.get_item("file")?)?;
    }
    Ok((
        obj!(py,"title"=>title,"messages"=>placeholder.get_item("messages")?,"item"=>item),
        files,
    ))
}
