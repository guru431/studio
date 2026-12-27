//! Настройки и каталог MCP. Сервер передаёт только инструменты с проверенным доступом.
use crate::digests::sha256_hex;
use crate::instructions::mcp_effective;
use crate::schema::{at, is};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Hints<'py> = (Value<'py>, usize, usize);
type Policy<'py> = (String, Dict<'py>);
type Selection<'py> = (Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
fn mcp_ids_valid(ids: &Value<'_>, maximum: usize) -> PyResult<bool> {
    let Ok(ids) = ids.cast::<PyList>() else {
        return Ok(false);
    };
    if ids.len() > maximum {
        return Ok(false);
    }
    let seen = PySet::empty(ids.py())?;
    for id in ids {
        if !id.is_exact_instance_of::<PyInt>() {
            return Ok(false);
        }
        seen.add(id)?;
    }
    Ok(seen.len() == ids.len())
}

#[pyfunction]
fn mcp_name_valid(name: &Value<'_>) -> bool {
    name.extract::<&str>()
        .is_ok_and(|s| !trim(s).is_empty() && s.bytes().all(|c| c >= 32))
}

fn ascii(value: &Value<'_>, max: usize) -> bool {
    value
        .extract::<&str>()
        .is_ok_and(|s| s.len() <= max && s.bytes().all(|b| (32..=126).contains(&b)))
}

#[pyfunction]
fn mcp_connection_values<'py>(
    token: &Value<'py>,
    headers: &Value<'py>,
    previous: &Dict<'py>,
    forbidden: &Value<'py>,
) -> PyResult<Option<(Value<'py>, Dict<'py>)>> {
    let py = previous.py();
    let token = if token.is_none() {
        previous
            .get_item("token")?
            .unwrap_or_else(|| PyString::new(py, "").into_any())
    } else {
        token.clone()
    };
    if !ascii(&token, usize::MAX) {
        return Ok(None);
    }
    let kept = previous
        .get_item("headers")?
        .map(|v| v.cast_into::<PyDict>())
        .transpose()?
        .unwrap_or_else(|| PyDict::new(py));
    let fields = if headers.is_none() {
        &kept
    } else {
        headers.cast::<PyDict>()?
    };
    if fields.len() > 32 {
        return Ok(None);
    }
    let result = PyDict::new(py);
    for (key, value) in fields {
        let Ok(name) = key.extract::<&str>() else {
            return Ok(None);
        };
        if name.is_empty()
            || !name
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_\x60|~".contains(&b))
            || forbidden.contains(name.to_ascii_lowercase())?
        {
            return Ok(None);
        }
        let value = if value.is_none() {
            let Some(stored) = kept.get_item(&key)? else {
                return Ok(None);
            };
            stored
        } else {
            value
        };
        if !ascii(&value, 8192) {
            return Ok(None);
        }
        result.set_item(key, value)?;
    }
    Ok(Some((token, result)))
}

#[pyfunction]
fn mcp_session_valid(session: &Value<'_>) -> bool {
    session.is_none()
        || session
            .extract::<&str>()
            .is_ok_and(|v| v.len() <= 1024 && v.bytes().all(|c| c.is_ascii_graphic()))
}

// Сортировка и экранирование JSON определяют уже сохранённые подписи контрактов.
#[pyfunction]
fn mcp_signature(tool: &Dict<'_>) -> PyResult<String> {
    let py = tool.py();
    let declaration = PyDict::new(py);
    for key in [
        "name",
        "description",
        "title",
        "inputSchema",
        "outputSchema",
        "annotations",
        "_meta",
    ] {
        if let Some(value) = tool.get_item(key)? {
            declaration.set_item(key, value)?;
        }
    }
    let opts = obj!(py, "sort_keys"=>true,"separators"=>(",",":"),"ensure_ascii"=>true);
    let json = py
        .import("json")?
        .getattr("dumps")?
        .call((declaration,), Some(&opts))?;
    sha256_hex(&json.call_method0("encode")?)
}

fn approved_signature(tool: &Dict<'_>, approved: &Dict<'_>, digest: &str) -> PyResult<bool> {
    let name = tool.as_any().get_item("name")?;
    let Some(record) = approved.get_item(name)? else {
        return Ok(false);
    };
    record.call_method1("get", ("signature",))?.eq(digest)
}

#[pyfunction]
fn mcp_review<'a>(tool: &Dict<'_>, mode: &'a str, approved: &Dict<'_>) -> PyResult<&'a str> {
    if mode == "inherit" || approved_signature(tool, approved, &mcp_signature(tool)?)? {
        return Ok("inherit");
    }
    Ok(mode)
}

#[pyfunction]
fn mcp_contract_decision(
    tools: &Value<'_>,
    name: &Value<'_>,
    offered: &Value<'_>,
    confirmed: &Value<'_>,
    mode: &str,
    approved: &Dict<'_>,
) -> PyResult<&'static str> {
    if mode == "inherit" {
        return Ok("allow");
    }
    for tool in tools.try_iter()? {
        let tool = tool?;
        if !at(&tool, &["name"]).is_some_and(|n| n.eq(name).unwrap_or(false))
            || !at(&tool, &["inputSchema"]).is_some_and(|v| v.is_instance_of::<PyDict>())
        {
            continue;
        }
        let spec = tool.cast::<PyDict>()?;
        let current = mcp_signature(spec)?;
        if !offered.is_none() && mcp_signature(offered.cast()?)? != current {
            return Ok("changed");
        }
        if approved_signature(spec, approved, &current)?
            || mode == "confirm" && confirmed.eq(&current)?
        {
            return Ok("allow");
        }
        break;
    }
    Ok("review")
}

fn tool_hint<'py>(tool: &Dict<'py>, rules: &Dict<'py>, hints: &Hints<'py>) -> PyResult<Dict<'py>> {
    let py = tool.py();
    let rule = rules
        .get_item(tool.as_any().get_item("name")?)?
        .unwrap_or_else(|| py.None().into_bound(py));
    mcp_effective(py, tool, &rule, &hints.0, hints.1, hints.2)
}

fn caption<'py>(tool: &Value<'py>, field: &str, limit: isize) -> PyResult<Value<'py>> {
    let Some(text) = at(tool, &[field]).filter(|v| v.is_instance_of::<PyString>()) else {
        return Ok(PyString::new(tool.py(), "").into_any());
    };
    text.call_method0("strip")?
        .get_item(PySlice::new(tool.py(), 0, limit, 1))
}

#[pyfunction]
fn mcp_catalog_tools<'py>(
    tools: &List<'py>,
    rules: &Dict<'py>,
    policy: Policy<'py>,
    hints: Hints<'py>,
) -> PyResult<List<'py>> {
    let result = PyList::empty(tools.py());
    for tool in tools {
        let tool = tool.cast::<PyDict>()?;
        let review = mcp_review(tool, &policy.0, &policy.1)?;
        if review == "deny" {
            continue;
        }
        let hint = tool_hint(tool, rules, &hints)?;
        let confirm = review == "confirm" || !hint.as_any().get_item("confirm")?.is_none();
        let card = obj!(tools.py(),"name"=>tool.as_any().get_item("name")?, "title"=>caption(tool,"title",160)?,
                      "description"=>caption(tool,"description",2000)?, "open_world"=>hint.as_any().get_item("open_world")?, "confirm"=>confirm);
        result.append(card)?;
    }
    Ok(result)
}

#[pyfunction]
fn mcp_chat_tools<'py>(
    tools: &List<'py>,
    rules: &Dict<'py>,
    policy: Policy<'py>,
    hints: Hints<'py>,
    selection: Selection<'py>,
    web: bool,
    automatic_source: bool,
) -> PyResult<List<'py>> {
    let (off, on, upload) = selection;
    let candidates = PyList::empty(tools.py());
    for tool in tools {
        let tool = tool.cast::<PyDict>()?;
        let review = mcp_review(tool, &policy.0, &policy.1)?;
        if review == "deny" {
            continue;
        }
        let name = tool.as_any().get_item("name")?;
        let hint = tool_hint(tool, rules, &hints)?;
        let world = hint.as_any().get_item("open_world")?.is_truthy()?;
        let confirm = !hint.as_any().get_item("confirm")?.is_none();
        let gated = name.eq(&upload)? && confirm && !on.contains(&name)?;
        if off.contains(&name)? || world && !web || gated {
            continue;
        }
        candidates.append((
            tool,
            world,
            automatic_source && !confirm && review == "inherit",
        ))?;
    }
    Ok(candidates)
}

#[pyfunction]
fn mcp_without_specs<'py>(specs: &List<'py>, names: &Value<'py>) -> PyResult<List<'py>> {
    let kept = PyList::empty(specs.py());
    for spec in specs {
        if !names.contains(spec.get_item("function")?.get_item("name")?)? {
            kept.append(spec)?;
        }
    }
    Ok(kept)
}

#[pyfunction]
fn mcp_section_tools<'py>(
    tools: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<(List<'py>, bool, bool)> {
    let by_name = PyDict::new(tools.py());
    for tool in tools.try_iter()? {
        let tool = tool?;
        if let Some(name) = at(&tool, &["name"]).filter(|v| v.is_instance_of::<PyString>()) {
            by_name.set_item(name, tool)?;
        }
    }
    let selected = PyList::empty(tools.py());
    for (name, tool) in &by_name {
        if !allowed.contains(&name)? {
            continue;
        }
        if let Some(schema) = at(&tool, &["inputSchema"]).filter(|v| is(v, &["type"], "object")) {
            selected.append((name, tool, schema))?;
        }
    }
    Ok((
        selected,
        by_name.contains("artifact_upload")?,
        by_name.contains("job_status")? && by_name.contains("job_result")?,
    ))
}

#[pyfunction]
fn mcp_cache_put(
    cache: &Dict<'_>,
    key: &Value<'_>,
    value: &Value<'_>,
    maximum: usize,
) -> PyResult<()> {
    if cache.contains(key)? {
        cache.del_item(key)?;
    }
    cache.set_item(key, value)?;
    while cache.len() > maximum {
        let Some((old, _)) = cache.iter().next() else {
            break;
        };
        cache.del_item(old)?;
    }
    Ok(())
}

#[pyfunction]
fn mcp_cache_forget(cache: &Dict<'_>, sid: &Value<'_>) -> PyResult<()> {
    for key in cache.keys() {
        if key.get_item(0)?.eq(sid)? {
            cache.del_item(key)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn mcp_chat_media<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let item = PyDict::new(rows.py());
        for key in ["id", "name", "mime", "size", "created"] {
            item.set_item(key, row.get_item(key)?)?;
        }
        out.append(item)?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_ids_valid, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_name_valid, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_connection_values, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_session_valid, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_signature, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_review, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_decision, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_without_specs, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cache_put, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cache_forget, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_media, m)?)?;
    Ok(())
}
