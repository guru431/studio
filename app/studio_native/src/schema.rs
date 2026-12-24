//! Разбор объявлений MCP и подготовка сообщений для llm_ask.
use crate::knowledge::chunks;
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Layout = (Option<i64>, Option<usize>, usize);

pub(super) fn at<'py>(v: &Value<'py>, path: &[&str]) -> Option<Value<'py>> {
    let mut node = v.clone();
    for &key in path {
        node = node.cast::<PyDict>().ok()?.get_item(key).ok()??;
    }
    Some(node)
}
pub(super) fn items<'py>(node: Option<Value<'py>>) -> impl Iterator<Item = Value<'py>> {
    node.and_then(|v| v.cast_into::<PyList>().ok())
        .into_iter()
        .flatten()
}
pub(super) fn string(v: Value<'_>) -> Option<String> {
    v.extract().ok()
}
pub(super) fn is(v: &Value<'_>, path: &[&str], expected: &str) -> bool {
    at(v, path).is_some_and(|s| s.eq(expected).unwrap_or(false))
}
fn int(v: Value<'_>) -> Option<i64> {
    if !v.is_exact_instance_of::<PyInt>() {
        return None;
    }
    v.extract()
        .ok()
        .or_else(|| Some(if v.gt(0).ok()? { i64::MAX } else { i64::MIN }))
}
fn positive(v: Value<'_>) -> Option<usize> {
    int(v).filter(|n| *n > 0).map(|n| n as usize)
}

#[pyfunction]
pub fn valid_model_id(model: &Value<'_>, limit: usize) -> PyResult<bool> {
    let Ok(s) = model.extract::<&str>() else {
        return Ok(false);
    };
    Ok(!s.is_empty()
        && model.len()? <= limit
        && trim(s) == s
        && model.call_method0("isprintable")?.is_truthy()?)
}

#[pyfunction]
pub fn model_catalog<'py>(
    py: Python<'py>,
    payload: &Value<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    for item in items(at(payload, &["data"])).take(maximum) {
        if let Some(id) = at(&item, &["id"]) {
            if valid_model_id(&id, limit)? {
                out.set_item(id, item)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn declared_models(tool: &Value<'_>, limit: usize, maximum: usize) -> PyResult<Vec<String>> {
    let field = at(tool, &["schema", "properties", "model"]);
    let mut options = vec![];
    if let Some(models) = at(tool, &["models"]).filter(|v| !v.is_none()) {
        options.extend(items(Some(models)).take(maximum));
    } else if let Some(field) = field {
        if let Some(value) = at(&field, &["const"]) {
            options.push(value);
        } else if let Some(values) = at(&field, &["enum"]) {
            options.extend(items(Some(values)).take(maximum));
        } else if let Some(default) = at(&field, &["default"]) {
            options.push(default);
        }
    }
    let mut out = vec![];
    for value in options.into_iter().take(maximum) {
        if valid_model_id(&value, limit)? {
            let name = value.extract::<String>()?;
            if !matches!(name.as_str(), "auto" | "default") {
                out.push(name);
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn service_models(
    data: &Value<'_>,
    paths: Vec<String>,
) -> (HashSet<String>, HashSet<String>, bool) {
    let mut chat = HashSet::new();
    let mut other = HashSet::new();
    if let Some(services) = at(data, &["services"]).and_then(|v| v.cast_into::<PyDict>().ok()) {
        for (key, service) in services.iter() {
            if let Some(model) = at(&service, &["model"]).and_then(string) {
                if key.eq("llm").unwrap_or(false) {
                    chat.insert(model);
                } else {
                    other.insert(model);
                }
            }
        }
    }
    let mut split = false;
    let mut authoritative = false;
    if let Some(limits) =
        at(data, &["declarations", "llm"]).filter(|v| is(v, &["object"], "limits"))
    {
        for group in items(at(&limits, &["services"])) {
            let Some(names) = at(&group, &["names"]).filter(|n| n.is_instance_of::<PyList>())
            else {
                continue;
            };
            let is_chat = at(&group, &["gateway_path"])
                .and_then(string)
                .is_some_and(|s| paths.contains(&s));
            split |= is_chat;
            let target = if is_chat { &mut chat } else { &mut other };
            target.extend(
                items(Some(names))
                    .filter_map(string)
                    .filter(|s| !s.is_empty()),
            );
            if is_chat {
                authoritative |= at(&group, &["complete"])
                    .is_some_and(|s| s.cast::<PyBool>().is_ok_and(|b| b.is_true()));
                for model in items(at(&group, &["models"]))
                    .filter_map(string)
                    .filter(|s| !s.is_empty())
                {
                    authoritative = true;
                    chat.insert(model);
                }
            }
        }
    }
    (chat, other, split && !authoritative)
}

fn union<'py>(node: &Value<'py>, first: &str, second: &str) -> Option<Value<'py>> {
    at(node, &[first])
        .filter(|v| v.is_truthy().unwrap_or(false))
        .or_else(|| at(node, &[second]))
}

fn branches<'py>(node: &Value<'py>, first: &str, second: &str) -> Vec<Value<'py>> {
    if let Some(union) = union(node, first, second).filter(|v| v.is_truthy().unwrap_or(false)) {
        items(Some(union)).collect()
    } else {
        vec![node.clone()]
    }
}

fn content<'py>(tool: &Value<'py>) -> Option<Value<'py>> {
    at(
        tool,
        &[
            "schema",
            "properties",
            "messages",
            "items",
            "properties",
            "content",
        ],
    )
}

#[pyfunction]
pub fn chat_attachments(tool: &Value<'_>) -> bool {
    let Some(content) = content(tool) else {
        return false;
    };
    for field in ["anyOf", "oneOf"] {
        for branch in items(at(&content, &[field])).filter(|v| is(v, &["type"], "array")) {
            let Some(parts) = at(&branch, &["items"]) else {
                continue;
            };
            let mut text = false;
            let mut image = false;
            for part in items(union(&parts, "anyOf", "oneOf")) {
                let ty = at(&part, &["properties", "type", "const"]).and_then(string);
                text |= ty.as_deref() == Some("text");
                image |= ty.as_deref() == Some("image_url");
            }
            if text && image {
                return true;
            }
        }
    }
    false
}

#[pyfunction]
pub fn chat_text_layout(tool: &Value<'_>, default_count: usize) -> Layout {
    let Some(content) = content(tool) else {
        return (None, None, 0);
    };
    let mut layout = (None, None, 0);
    for branch in branches(&content, "anyOf", "oneOf") {
        if is(&branch, &["type"], "string") {
            if let Some(max) = at(&branch, &["maxLength"]).and_then(int) {
                layout.0 = Some(max);
            }
        }
        if !is(&branch, &["type"], "array") {
            continue;
        }
        let Some(items) = at(&branch, &["items"]) else {
            continue;
        };
        for variant in branches(&items, "oneOf", "anyOf") {
            if !is(&variant, &["properties", "type", "const"], "text")
                || !is(&variant, &["properties", "text", "type"], "string")
            {
                continue;
            }
            let size = at(&variant, &["properties", "text", "maxLength"]).filter(|v| !v.is_none());
            let count = at(&branch, &["maxItems"]).map_or(Some(default_count), positive);
            let part = size.clone().and_then(positive);
            if count.is_none() || size.is_some() && part.is_none() {
                layout.1 = None;
                layout.2 = 0;
            } else {
                layout.1 = part;
                layout.2 = count.unwrap_or_default();
            }
        }
    }
    layout
}

#[pyfunction]
pub fn chat_message_limit(tool: &Value<'_>, default_count: usize) -> usize {
    at(tool, &["schema", "properties", "messages", "maxItems"])
        .and_then(positive)
        .map_or(default_count, |n| n.min(default_count))
}

#[pyfunction]
pub fn chat_sampling(tool: &Value<'_>, keys: Vec<String>) -> Vec<String> {
    keys.into_iter()
        .filter(|key| {
            key != "reasoning_effort"
                && matches!(
                    at(tool, &["schema", "properties", key, "type"])
                        .and_then(string)
                        .as_deref(),
                    Some("number" | "integer")
                )
        })
        .collect()
}

#[pyfunction]
pub fn thinking_field(properties: &Value<'_>) -> PyResult<Option<&'static str>> {
    for name in ["enable_thinking", "thinking"] {
        let Some(prop) = at(properties, &[name]) else {
            continue;
        };
        if is(&prop, &["type"], "boolean") && at(&prop, &["const"]).is_none() {
            if let Some(choices) = at(&prop, &["enum"]).filter(|c| !c.is_none()) {
                if !choices.eq(vec![true, false])? && !choices.eq(vec![false, true])? {
                    continue;
                }
            }
            return Ok(Some(name));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn chat_controls<'py>(py: Python<'py>, tool: &Value<'py>) -> PyResult<Dict<'py>> {
    let properties =
        at(tool, &["schema", "properties"]).unwrap_or_else(|| py.None().into_bound(py));
    let mut levels = vec![];
    let mut off = false;
    if let Some(effort) =
        at(&properties, &["reasoning_effort"]).filter(|e| is(e, &["type"], "string"))
    {
        let fixed = at(&effort, &["const"]);
        let choices = at(&effort, &["enum"]).filter(|v| !v.is_none());
        let has = |s: &str| -> PyResult<bool> {
            if let Some(c) = &fixed {
                return c.eq(s);
            }
            if let Some(c) = &choices {
                return Ok(c.is_instance_of::<PyList>() && c.contains(s)?);
            }
            Ok(true)
        };
        for s in ["low", "medium", "high"] {
            if has(s)? {
                levels.push(s);
            }
        }
        off = (fixed.is_some() || choices.is_some()) && has("none")?;
    }
    let out = PyDict::new(py);
    out.set_item("mcp_ok", is(&properties, &["tools", "type"], "array"))?;
    out.set_item(
        "thinking_ok",
        thinking_field(&properties)?.is_some() || off && !levels.is_empty(),
    )?;
    out.set_item("effort_levels", levels)?;
    Ok(out)
}

fn multipart<'py>(
    py: Python<'py>,
    parts: &List<'py>,
    stride: usize,
    count: usize,
) -> PyResult<Option<List<'py>>> {
    let mut lengths = Vec::with_capacity(parts.len());
    for part in parts.iter() {
        lengths.push(if is(&part, &["type"], "text") {
            part.get_item("text")?.len()?
        } else {
            0
        });
    }
    let Some(needed) = crate::chat::text_parts(lengths, stride, count) else {
        return Ok(None);
    };
    if needed == parts.len() {
        return Ok(Some(parts.clone()));
    }
    let out = PyList::empty(py);
    for part in parts.iter() {
        if is(&part, &["type"], "text") && part.get_item("text")?.len()? > stride {
            let value = part.get_item("text")?;
            for s in chunks(py, value.extract()?, stride, 0)? {
                let p = part.cast::<PyDict>()?.copy()?;
                p.set_item("text", s)?;
                out.append(p)?;
            }
        } else {
            out.append(part)?;
        }
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn fit_chat_text<'py>(
    py: Python<'py>,
    messages: &List<'py>,
    layout: Layout,
) -> PyResult<Option<List<'py>>> {
    let (plain, part, count) = layout;
    if plain.is_none() && part.is_none() {
        return Ok(Some(messages.clone()));
    }
    let out = PyList::empty(py);
    for msg in messages.iter() {
        if !is(&msg, &["role"], "user") {
            out.append(msg)?;
            continue;
        }
        let value = msg.get_item("content")?;
        let parts = if value.is_instance_of::<PyString>() {
            let len = value.len()?;
            if plain.is_none_or(|max| max >= 0 && len <= max as usize) {
                out.append(msg)?;
                continue;
            }
            let stride = part.unwrap_or(len);
            if count == 0 || stride == 0 || len > stride.saturating_mul(count) {
                return Ok(None);
            }
            let s = PyDict::new(py);
            s.set_item("type", "text")?;
            s.set_item("text", &value)?;
            let single = PyList::new(py, [s])?;
            multipart(py, &single, stride, count)?
        } else if let (Ok(parts), Some(stride)) = (value.cast::<PyList>(), part) {
            multipart(py, parts, stride, count)?
        } else {
            out.append(msg)?;
            continue;
        };
        let Some(parts) = parts else { return Ok(None) };
        if value.is(&parts) {
            out.append(msg)?;
        } else {
            let copy = msg.cast::<PyDict>()?.copy()?;
            copy.set_item("content", parts)?;
            out.append(copy)?;
        }
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn field_limits<'py>(
    py: Python<'py>,
    prop: &Value<'py>,
    maximum: f64,
    enum_max: usize,
    text_max: usize,
) -> PyResult<Option<Dict<'py>>> {
    let Ok(prop) = prop.cast::<PyDict>() else {
        return Ok(None);
    };
    let numeric = |v: &Value<'_>| {
        !v.is_instance_of::<PyBool>()
            && (v.is_instance_of::<PyInt>() || v.is_instance_of::<pyo3::types::PyFloat>())
            && v.extract::<f64>()
                .is_ok_and(|n| n.is_finite() && n.abs() <= maximum)
    };
    let low = prop.get_item("minimum")?.filter(|v| !v.is_none());
    let high = prop.get_item("maximum")?.filter(|v| !v.is_none());
    if low.iter().chain(high.iter()).any(|n| !numeric(n)) {
        return Ok(None);
    }
    if let (Some(a), Some(b)) = (&low, &high) {
        if a.gt(b)? {
            return Ok(None);
        }
    }
    let choices = prop.get_item("enum")?.filter(|v| !v.is_none());
    if let Some(values) = &choices {
        let Ok(list) = values.cast::<PyList>() else {
            return Ok(None);
        };
        if list.is_empty() || list.len() > enum_max {
            return Ok(None);
        }
        for item in list.iter() {
            if !numeric(&item) && (!item.is_instance_of::<PyString>() || item.len()? > text_max) {
                return Ok(None);
            }
        }
    }
    let d = PyDict::new(py);
    d.set_item("min", low)?;
    d.set_item("max", high)?;
    d.set_item("enum", choices)?;
    Ok(Some(d))
}
