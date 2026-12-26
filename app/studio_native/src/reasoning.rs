//! Настройки рассуждения, параметры и вложения страницы диалога.
use crate::{generation, preferences, providers};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn sampling<'py>(row: &Value<'py>) -> PyResult<Value<'py>> {
    let raw = row.get_item("sampling")?;
    if raw.is_truthy()? {
        row.py().import("json")?.call_method1("loads", (raw,))
    } else {
        Ok(PyDict::new(row.py()).into_any())
    }
}

#[pyfunction]
pub fn reasoning_options<'py>(
    row: &Value<'py>,
    mode: Option<&str>,
    mcp_thinking: bool,
    provider: Option<&str>,
) -> PyResult<(Option<bool>, Dict<'py>)> {
    let py = row.py();
    let enabled = row.get_item("thinking")?.is_truthy()?;
    let explicit = sampling(row)?.call_method1("get", ("reasoning_effort",))?;
    let level = if explicit.is_none() {
        row.get_item("effort")?
    } else {
        explicit.clone()
    };
    // None означает модель MCP, пустая строка — API без переключателя.
    let Some(mode) = mode else {
        let params = obj!(py, "reasoning_effort" => level);
        if mcp_thinking {
            params.set_item("thinking", enabled)?;
        }
        return Ok((mcp_thinking.then_some(enabled), params));
    };
    if !mode.is_empty() {
        let level = level.extract::<Option<String>>()?;
        let params = generation::thinking_params(py, mode, enabled, level.as_deref())?;
        if enabled && mode == "template" && explicit.is_truthy()? {
            params.set_item("reasoning_effort", explicit)?;
        }
        return Ok((Some(enabled), params));
    }
    let params = match provider {
        Some(name) if !name.is_empty() && !level.is_none() => {
            providers::effort_params(name, &level)?
        }
        _ => PyDict::new(py),
    };
    if params.is_empty() && explicit.is_truthy()? {
        params.set_item("reasoning_effort", explicit)?;
    }
    Ok((None, params))
}

#[pyfunction]
pub fn dialog_settings<'py>(
    row: &Value<'py>,
    thinking: &Value<'py>,
    levels: &Value<'py>,
    ids: &Value<'py>,
    key: &str,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let (off, on) = preferences::tool_state(&row.get_item("mcp_tools_off")?, key)?;
    let sorted = py.import("builtins")?.getattr("sorted")?;
    let tools = |entries: Dict<'py>| -> PyResult<_> {
        let names = PyDict::new(py);
        for (sid, group) in entries.iter() {
            names.set_item(sid.str()?, sorted.call1((group,))?)?;
        }
        Ok(names)
    };
    Ok(obj!(py,
        "thinking" => row.get_item("thinking")?.is_truthy()?,
        "thinking_ok" => thinking.is_truthy()?,
        "effort" => row.get_item("effort")?,
        "effort_levels" => levels,
        "effort_ok" => levels.is_truthy()?,
        "sampling" => sampling(row)?,
        "mcp_ids" => ids,
        "mcp_off" => py.import("json")?.call_method1("loads", (row.get_item("mcp_off")?,))?,
        "mcp_tools_off" => tools(off)?,
        "mcp_tools_on" => tools(on)?,
    ))
}

#[pyfunction]
pub fn dialog_attachments<'py>(
    atts: &Dict<'py>,
) -> PyResult<(List<'py>, List<'py>, Bound<'py, PySet>)> {
    let files = PyList::empty(atts.py());
    let docs = PyList::empty(atts.py());
    let linked = PySet::empty(atts.py())?;
    for (_, group) in atts.iter() {
        for item in group.try_iter()? {
            let item = item?;
            if item.get_item("kind")?.eq("document")? {
                docs.append(item.get_item("id")?)?;
            }
            let source = item.get_item("source_transcript_id")?;
            if !source.is_none() {
                linked.add(source)?;
            }
            files.append(item)?;
        }
    }
    Ok((files, docs, linked))
}

#[pyfunction]
pub fn model_probe<'py>(items: &Value<'py>, wire: &Value<'py>) -> PyResult<(Value<'py>, bool)> {
    let empty = PyDict::new(items.py());
    for item in items.try_iter()? {
        let item = item?;
        if item.get_item("id")?.eq(wire)? {
            let params = item.call_method1("get", ("parameters", empty))?;
            let probe = item.is_truthy()? && !params.is_truthy()?;
            return Ok((params, probe));
        }
    }
    Ok((empty.into_any(), false))
}

#[pyfunction]
pub fn profile_suggestions<'py>(items: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(items.py());
    for item in items.try_iter()? {
        let item = item?;
        out.append(obj!(items.py(), "title" => item.get_item("title")?,
            "text" => item.get_item("text")?, "source" => "profile"))?;
    }
    Ok(out)
}
