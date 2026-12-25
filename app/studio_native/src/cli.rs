//! Пакеты Studio CLI. Доступ, повторная авторизация и адрес модели проверяются сервером.
use crate::{
    schema::{at, is, string},
    text::trim,
    wire::within_budget,
};
use pyo3::exceptions::{PyPermissionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn cli_payload<'py>(
    chunks: &Value<'py>,
    purpose: Option<&str>,
    maximum: usize,
    values: usize,
) -> PyResult<Dict<'py>> {
    let py = chunks.py();
    let decode = py.import("base64")?.getattr("b64decode")?;
    let kw = obj!(py, "validate" => true);
    let mut raw = Vec::new();
    for chunk in chunks.try_iter()? {
        let part = decode.call((chunk?,), Some(&kw))?.cast_into::<PyBytes>()?;
        let data = part.as_bytes();
        if data.len() > maximum.saturating_sub(raw.len()) {
            return Err(PyValueError::new_err(()));
        }
        raw.extend_from_slice(data);
    }
    if !within_budget(&raw, values) {
        return Err(PyValueError::new_err(()));
    }
    let data = PyBytes::new(py, &raw);
    drop(raw);
    let body = py.import("json")?.call_method1("loads", (data,))?;
    if !at(&body, &["messages"]).is_some_and(|v| v.is_instance_of::<PyList>()) {
        return Err(PyValueError::new_err(()));
    }
    if purpose == Some("agent") {
        let mut pending = vec![body.clone()];
        while let Some(node) = pending.pop() {
            if let Ok(d) = node.cast::<PyDict>() {
                if is(&node, &["type"], "image") || is(&node, &["type"], "document") {
                    return Err(PyPermissionError::new_err(()));
                }
                pending.extend(d.iter().map(|(_, v)| v).filter(container));
            } else if let Ok(seq) = node.cast::<PyList>() {
                pending.extend(seq.iter().filter(container));
            }
        }
    }
    Ok(body.cast_into::<PyDict>()?)
}
fn container(node: &Value<'_>) -> bool {
    node.is_instance_of::<PyList>() || node.is_instance_of::<PyDict>()
}

#[pyfunction]
pub fn cli_probe<'py>(
    kind: Option<&str>,
    model: &Value<'py>,
    image: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = model.py();
    let message = obj!(py, "role" => "user", "content" => "OK");
    let payload =
        obj!(py, "model" => model, "messages" => PyList::new(py, [&message])?, "max_tokens" => 1);
    match kind {
        Some("tools") => {
            let schema = obj!(py, "type" => "object",
                "properties" => PyDict::new(py),"additionalProperties"=>false);
            let tool = obj!(py, "name" => "check", "description" => "Check availability",
                    "input_schema" => schema);
            payload.set_item("max_tokens", 64)?;
            payload.set_item("tools", PyList::new(py, [tool])?)?;
            payload.set_item("tool_choice", obj!(py, "type" => "tool", "name" => "check"))?;
        }
        Some("vision") => {
            payload.set_item("max_tokens", 16)?;
            let source = obj!(py, "type" => "base64", "media_type" => "image/png", "data" => image);
            let picture = obj!(py, "type" => "image", "source" => source);
            let text = obj!(py, "type" => "text", "text" => "Name the color in one English word.");
            message.set_item("content", PyList::new(py, [picture, text])?)?;
        }
        _ => (),
    }
    Ok(payload)
}

#[pyfunction]
pub fn cli_warning(content: &Bound<'_, PyList>, kind: Option<&str>) -> Option<&'static str> {
    if kind == Some("tools") {
        return (!content.iter().any(|v| {
            is(&v, &["type"], "tool_use")
                && is(&v, &["name"], "check")
                && at(&v, &["input"])
                    .is_some_and(|raw| raw.cast::<PyDict>().is_ok_and(|d| d.is_empty()))
                && at(&v, &["id"]).is_some_and(|id| id.is_truthy().unwrap_or(false))
        }))
        .then_some("tools");
    }
    let text: String = content
        .iter()
        .filter_map(|v| at(&v, &["text"]).and_then(string))
        .collect();
    let text = trim(&text);
    (kind == Some("vision") && !text.trim_end_matches('.').eq_ignore_ascii_case("blue")
        || kind == Some("text") && text.is_empty())
    .then_some("model")
}
