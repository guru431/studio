//! Подготовка контекста, вложений и инструментов хода.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::schema::{at, is, items};

#[pyfunction]
pub fn excerpt_guess<'py>(
    cut: &Value<'py>,
    own: &Value<'py>,
    block: &str,
    guess: &Bound<'py, PyString>,
) -> PyResult<(Dict<'py>, String)> {
    let excerpts = PyDict::new(cut.py());
    let mut history = false;
    for id in cut.try_iter()? {
        let id = id?;
        history = history || !own.contains(&id)?;
        excerpts.set_item(id, guess)?;
    }
    let mut prefix = block.to_owned();
    if history {
        prefix.push_str(guess.to_str()?);
    }
    Ok((excerpts, prefix))
}

#[pyfunction]
pub fn excerpt_actions<'py>(
    docs: &List<'py>,
    cut: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    let adopt = PyList::empty(docs.py());
    let release = PyList::empty(docs.py());
    for row in docs {
        let id = row.get_item("id")?;
        if cut.contains(&id)? {
            adopt.append((id, row.get_item("name")?, row.get_item("text")?))?;
        } else {
            release.append(id)?;
        }
    }
    Ok((adopt, release))
}

#[pyfunction]
pub fn photo_ids<'py>(messages: &List<'py>) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(messages.py())?;
    for message in messages {
        for part in items(at(&message, &["content"])) {
            if let Some(id) = at(&part, &["media_id"]) {
                ids.add(id)?;
            }
        }
    }
    Ok(ids)
}

#[pyfunction]
pub fn photo_index(urls: &Dict<'_>, refs: Option<&Dict<'_>>) -> PyResult<Vec<String>> {
    let mut missing = Vec::new();
    for (id, url) in urls {
        if url.is_none() {
            missing.push(id.extract()?);
        } else if let Some(refs) = refs {
            if url.is_truthy()? {
                refs.set_item(url, id)?;
            }
        }
    }
    missing.sort_unstable();
    Ok(missing)
}

#[pyfunction]
pub fn active_summary_id<'py>(
    stored: &Value<'py>,
    rows: &List<'py>,
    upto: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if stored.is_none() {
        return Ok(None);
    }
    let index = stored.get_item(1)?.extract::<usize>()?;
    // Строки за границей пересказа уже не влияют на применимость шапки.
    for (i, row) in rows.iter().enumerate() {
        let id = row.get_item("id")?;
        if id.eq(upto)? {
            return Ok(None);
        }
        if i == index {
            return Ok(Some(id));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn summary_error<'py>(
    detail: &Value<'py>,
    words: &Dict<'py>,
    compacting: &Value<'py>,
    busy: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let Ok(data) = detail.cast::<PyDict>() else {
        return Ok(None);
    };
    let Some(code) = data.get_item("code")? else {
        return Ok(None);
    };
    let replacement = if code.eq("busy")? && compacting.eq(data.get_item("message")?)? {
        Some(busy.clone())
    } else {
        words.get_item(code)?
    };
    if let Some(v) = replacement {
        let out = data.copy()?;
        out.set_item("message", v)?;
        return Ok(Some(out));
    }
    Ok(None)
}

#[pyfunction]
pub fn builtin_text<'py>(step: &Value<'py>, part_cut: &Value<'py>) -> PyResult<Value<'py>> {
    if let Some(err) = at(step, &["error"]) {
        return Ok(PyString::new(step.py(), &format!("Ошибка инструмента: {err}")).into_any());
    }
    if is(step, &["kind"], "part")
        && !at(step, &["text"]).is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        return Ok(part_cut.clone());
    }
    step.get_item("text")
}

#[pyfunction]
pub fn builtin_specs<'py>(
    initial: &Bound<'py, PyTuple>,
    native: &Value<'py>,
    enabled: &Value<'py>,
    extra: &Bound<'py, PyTuple>,
) -> PyResult<List<'py>> {
    let tools = initial.to_list();
    for entry in native.try_iter()? {
        let spec = entry?;
        if enabled.contains(spec.get_item("function")?.get_item("name")?)? {
            tools.append(spec)?;
        }
    }
    for spec in extra {
        if !spec.is_none() {
            tools.append(spec)?;
        }
    }
    Ok(tools)
}

#[pyfunction]
pub fn unknown_tool(error: &Value<'_>, text: &Value<'_>) -> PyResult<bool> {
    if at(error, &["code"]).is_some_and(|v| v.eq(-32602).unwrap_or(false)) {
        return Ok(true);
    }
    let message = at(error, &["message"]).filter(|v| v.is_truthy().unwrap_or(false));
    let words = message.as_ref().unwrap_or(text);
    Ok(words.is_instance_of::<PyString>()
        && words.call_method0("lower")?.contains("unknown tool")?)
}
