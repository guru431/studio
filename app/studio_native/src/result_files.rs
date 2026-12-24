//! Представление результата MCP. Сервер выдаёт билеты только для отобранных файлов.
use crate::contracts::{clean, mcp_artifacts, mcp_first_text, mcp_result_text};
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Download<'py> = (String, String, String, Dict<'py>);
type View<'py> = (String, Bound<'py, PyList>, Vec<Download<'py>>);

fn details(info: &Dict<'_>, item: &Value<'_>, id: &str) -> PyResult<()> {
    let Some(path) = at(item, &["path"]).filter(|v| v.is_instance_of::<PyString>()) else {
        return Ok(());
    };
    let Some(expires) = at(item, &["expires_at"]) else {
        return Ok(());
    };
    if expires.is_none()
        || (expires.is_exact_instance_of::<PyInt>() || expires.is_exact_instance_of::<PyFloat>())
            && expires.ge(0)?
            && expires.lt(4_102_444_800u64)?
    {
        info.set_item("path", path)?;
        info.set_item("expires_at", expires)?;
        info.set_item("artifact_id", id)?;
    }
    Ok(())
}

#[pyfunction]
pub fn present_files<'py>(
    result: &Dict<'py>,
    jobs: bool,
    inline: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<View<'py>> {
    let py = result.py();
    let files = PyList::empty(py);
    let mut downloads = Vec::new();
    for block in items(result.get_item("content")?) {
        let Some(mime) = at(&block, &["mimeType"]).filter(|v| v.is_instance_of::<PyString>())
        else {
            continue;
        };
        if !inline.contains(&mime)? {
            continue;
        }
        let Some(bytes) =
            at(&block, &["data"]).filter(|v| v.extract::<&str>().is_ok_and(|s| s.is_ascii()))
        else {
            continue;
        };
        if at(&block, &["type"])
            .is_some_and(|v| matches!(v.extract::<&str>(), Ok("image" | "audio")))
        {
            files.append(obj!(py, "mime" => mime, "base64" => bytes))?;
        }
    }
    let Some(data) = result
        .get_item("structuredContent")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    else {
        return Ok((mcp_first_text(result, 60000)?, files, downloads));
    };
    let metadata = PyDict::new(py);
    if jobs {
        for item in items(data.get_item("artifacts")?).take(128) {
            if let Some(id) = at(&item, &["id"]).filter(|v| v.is_instance_of::<PyString>()) {
                metadata.set_item(id, item)?;
            }
        }
    }
    for (aid, mut mime, name) in mcp_artifacts(&data)? {
        if !allowed.contains(&mime)? {
            mime = "application/octet-stream".to_owned();
        }
        let plain = name
            .rsplit(['\\', '/'])
            .next()
            .unwrap_or_default()
            .chars()
            .take(80)
            .collect();
        let info = obj!(py, "mime" => &mime, "name" => name);
        if let Some(item) = metadata.get_item(&aid)? {
            details(&info, &item, &aid)?;
        }
        downloads.push((aid, mime, plain, info));
    }
    let mut text = mcp_result_text(py, &data, 60000)?;
    if data
        .get_item("truncated")?
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        text = PyString::new(py, "Текст сокращён. Полный текст доступен в файле.\n").add(text)?;
    }
    if files.is_empty() && downloads.is_empty() && !text.is_truthy()? {
        let opts = obj!(py, "ensure_ascii" => false, "indent" => 2);
        text = py
            .import("json")?
            .call_method("dumps", (&data,), Some(&opts))?;
    }
    Ok((clean(Some(text), 60000)?, files, downloads))
}
