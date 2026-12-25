//! Устаревшие ссылки на документы MCP, локальные копии и отметки согласия.
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn valid_output(path: &Value<'_>, tool: &Value<'_>, tools: &Dict<'_>) -> PyResult<bool> {
    let Ok(s) = path.extract::<&str>() else {
        return Ok(false);
    };
    let Some(name) = s.strip_prefix("out/") else {
        return Ok(false);
    };
    if name.is_empty()
        || name.contains(['/', '\\'])
        || path.len()? > 259
        || !path.call_method0("isprintable")?.is_truthy()?
    {
        return Ok(false);
    }
    let Some(extensions) = tools.get_item(tool)? else {
        return Ok(false);
    };
    let lower = s.to_lowercase();
    for ext in extensions.try_iter()? {
        if lower.ends_with(ext?.extract::<&str>()?) {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn document_result<'py>(
    tool: &Value<'py>,
    text: &str,
    tools: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    static OUTPUT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^Готово: (out/[^/\\\r\n]{1,255}?\.[a-z0-9]+)(?:$| \(| — )").unwrap()
    });
    if !tools.contains(tool)? {
        return Ok(None);
    }
    let Some(m) = OUTPUT.captures(text.split('\n').next().unwrap_or_default()) else {
        return Ok(None);
    };
    let path = &m[1];
    let py = tool.py();
    if !valid_output(&PyString::new(py, path), tool, tools)? {
        return Ok(None);
    }
    Ok(Some(
        obj!(py, "path" => path, "name" => &path[4..], "mime" => "application/octet-stream"),
    ))
}

#[pyfunction]
pub fn chat_previews<'py>(step: &Dict<'py>, preview: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = step.py();
    let files = PyList::empty(py);
    for entry in items(step.get_item("files")?) {
        let Ok(file) = entry.cast::<PyDict>() else {
            continue;
        };
        let item = file.copy()?;
        if let Some(local) = at(&entry, &["local_media"]).filter(|v| v.is_truthy().unwrap_or(false))
        {
            let empty = PyString::new(py, "").into_any();
            let kind = preview.call1((
                file.get_item("name")?.unwrap_or_else(|| empty.clone()),
                file.get_item("mime")?.unwrap_or(empty),
            ))?;
            item.set_item("project_media_id", local)?;
            if matches!(kind.extract::<&str>(), Ok("html" | "svg" | "pdf" | "text")) {
                item.set_item("preview_kind", kind)?;
            }
        }
        files.append(item)?;
    }
    let out = step.copy()?;
    out.set_item("files", files)?;
    Ok(out)
}

#[pyfunction]
pub fn consent_view<'py>(
    data: &Dict<'py>,
    stamps: &Value<'py>,
    refused: &str,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(data.py());
    for row in stamps.try_iter()? {
        let row = row?;
        let sid = row.get_item(0)?.str()?;
        if let Some(value) = data.get_item(&sid)? {
            let current = row.get_item(1)?;
            if value.eq(&current)? {
                out.set_item(sid, "allowed")?;
            } else if value.eq(format!("{refused}{current}"))? {
                out.set_item(sid, "refused")?;
            }
        }
    }
    Ok(out)
}
