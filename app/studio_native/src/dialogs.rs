//! Представление сообщений, вариантов ответов и очищенного запроса.
use crate::schema::{at, items};
use crate::tool_view::public_step;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

/// `messages.skill` строки: {name, chars, parts} или None (нет или испорчен).
#[pyfunction]
pub fn skill_mark<'py>(raw: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    if !raw.is_truthy()? {
        return Ok(None);
    }
    let py = raw.py();
    let mark = match crate::agent_json::json_decode(raw) {
        Ok(v) => v,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok(None),
        Err(e) => return Err(e),
    };
    let Some(name) = at(&mark, &["name"]).filter(|v| v.is_instance_of::<PyString>()) else {
        return Ok(None);
    };
    let Some(chars) = at(&mark, &["chars"]).filter(|v| v.is_instance_of::<PyInt>()) else {
        return Ok(None);
    };
    if chars.lt(0)? {
        return Ok(None);
    }
    let parts = at(&mark, &["parts"]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    Ok(Some(
        obj!(py, "name" => name, "chars" => chars, "parts" => parts),
    ))
}

/// То, что дописал человек: текст сообщения без текста навыка (`content[chars:]` без ведущей пустой строки).
#[pyfunction]
pub fn human_text<'py>(row: &Value<'py>) -> PyResult<Value<'py>> {
    let content = row.get_item("content")?;
    let Some(mark) = skill_mark(&row.get_item("skill")?)? else {
        return Ok(content);
    };
    let start = mark
        .as_any()
        .get_item("chars")?
        .extract::<isize>()
        .unwrap_or(isize::MAX);
    content
        .get_item(PySlice::new(row.py(), start, isize::MAX, 1))?
        .call_method1("removeprefix", ("\n\n",))
}

fn close_group(group: &mut Vec<(bool, Dict<'_>)>) -> PyResult<()> {
    if group.len() > 1 {
        // Снимки делаются до добавления variants, чтобы не получить ссылку на себя.
        let variants = PyList::empty(group[0].1.py());
        for (_, item) in group.iter() {
            variants.append(item.copy()?)?;
        }
        for (shown, item) in group.iter() {
            if *shown {
                item.set_item("variants", &variants)?;
            }
        }
    }
    group.clear();
    Ok(())
}

#[pyfunction]
pub fn with_variants<'py>(rows: &Value<'py>, out: &List<'py>) -> PyResult<List<'py>> {
    let shown = PyList::empty(rows.py());
    let mut group = Vec::new();
    for (row, item) in rows.try_iter()?.zip(out.iter()) {
        let row = row?;
        let visible = !row.get_item("unchosen")?.is_truthy()?;
        if visible {
            shown.append(&item)?;
        }
        if row.get_item("role")?.eq("user")? {
            close_group(&mut group)?
        } else {
            group.push((visible, item.cast_into()?));
        }
    }
    close_group(&mut group)?;
    Ok(shown)
}

#[pyfunction]
pub fn message_view<'py>(
    row: &Value<'py>,
    attachments: &List<'py>,
    steps: &Value<'py>,
    pending: &Value<'py>,
    alive: bool,
    live: &Value<'py>,
    scan_failed: &str,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let current = if live.is_none() { row } else { live };
    let status = row.get_item("status")?;
    let role = row.get_item("role")?;
    let mut content = current.get_item("content")?;
    let mut error = py.None().into_bound(py);
    if live.is_none() && status.eq("error")? && role.eq("assistant")? {
        let saved = row.get_item("error")?;
        if saved.is_truthy()? {
            error = saved;
        } else if content
            .call_method1("startswith", (scan_failed,))?
            .is_truthy()?
        {
            error = content.clone();
        }
        if !error.is_none() && content.eq(&error)? {
            content = PyString::new(py, "").into_any();
        }
    }
    let tools = PyList::empty(py);
    for step in steps.try_iter()? {
        tools.append(public_step(step?.cast()?)?)?;
    }
    let id = row.get_item("id")?;
    let load = |key: &str| -> PyResult<Value<'py>> {
        let raw = row.get_item(key)?;
        if raw.is_truthy()? {
            crate::agent_json::json_decode(&raw)
        } else {
            Ok(py.None().into_bound(py))
        }
    };
    let out = obj!(py,
        "id" => &id,
        "role" => role,
        "content" => content,
        "cleaner_raw" => row.get_item("cleaner_raw")?,
        "cleaner_sent" => row.get_item("cleaner_request")?.is_truthy()?,
        "error" => error,
        "status" => &status,
        "via" => row.get_item("via")?,
        "model" => row.get_item("model")?,
        "created" => row.get_item("created")?,
        "live" => alive,
        "attachments" => attachments,
        "tools" => tools,
        "reasoning" => current.get_item("reasoning")?,
        "reasoning_sec" => current.get_item("reasoning_sec")?,
        "ocr" => at(live, &["ocr"]),
        "wait" => at(live, &["wait"]),
        "card" => at(live, &["card"]),
        "todo" => load("todo")?,
    );
    if status.eq("streaming")? {
        for k in ["usage", "gen_ms", "total_ms"] {
            out.set_item(k, py.None())?;
        }
    } else {
        out.set_item("usage", load("usage")?)?;
        for k in ["gen_ms", "total_ms"] {
            out.set_item(k, row.get_item(k)?)?;
        }
    }
    if row.get_item("applied_parameters")?.is_truthy()? {
        out.set_item("applied_parameters", load("applied_parameters")?)?;
    }
    out.set_item("skill", skill_mark(&row.get_item("skill")?)?)?;
    if pending.is_truthy()? && pending.contains(&id)? {
        out.set_item("pending", pending.get_item(&id)?)?;
    }
    if let Some(recovery) = at(live, &["recovery"]).filter(|v| v.is_truthy().unwrap_or(false)) {
        out.set_item("recovery", recovery)?;
    }
    if let Some(tokens) = at(live, &["turn_tokens"]).filter(|v| !v.is_none()) {
        out.set_item("turn_tokens", tokens)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn cleaner_view<'py>(body: &Dict<'py>, hide: bool) -> PyResult<Dict<'py>> {
    let py = body.py();
    let shown = PyList::empty(py);
    let mut hidden = false;
    for item in items(body.get_item("messages")?) {
        let Ok(m) = item.cast::<PyDict>() else {
            continue;
        };
        let text = |key| {
            at(m, &[key])
                .filter(|v| v.is_instance_of::<PyString>())
                .unwrap_or_else(|| PyString::new(py, "").into_any())
        };
        let role = text("role");
        if hide && role.eq("system")? {
            if !hidden {
                shown.append(obj!(py, "role" => "system", "content" => "", "hidden" => true))?;
            }
            hidden = true;
            continue;
        }
        hidden = false;
        let msg = obj!(py, "role" => &role, "content" => text("content"));
        if role.eq("assistant")? {
            if let Some(calls) = m
                .get_item("tool_calls")?
                .filter(|v| v.is_instance_of::<PyList>())
            {
                msg.set_item("tool_calls", calls)?;
            }
        } else if role.eq("tool")? {
            for k in ["tool_call_id", "name"] {
                if let Some(v) = m.get_item(k)?.filter(|v| v.is_instance_of::<PyString>()) {
                    msg.set_item(k, v)?;
                }
            }
        }
        shown.append(msg)?;
    }
    let counts = PyDict::new(py);
    if let Some(raw) = body
        .get_item("counts")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    {
        for (k, v) in raw {
            if k.is_instance_of::<PyString>() && v.is_exact_instance_of::<PyInt>() {
                counts.set_item(k, v)?;
            }
        }
    }
    let out = obj!(py, "messages" => shown, "tools" => 0, "counts" => counts);
    if let Some(n) = body
        .get_item("tools")?
        .filter(|v| v.is_exact_instance_of::<PyInt>())
    {
        out.set_item("tools", n)?;
    }
    Ok(out)
}
