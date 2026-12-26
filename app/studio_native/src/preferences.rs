//! Настройки MCP диалога. Проверка доступных серверов предшествует обновлению.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet};
use std::collections::BTreeSet;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn tool_names<'py>(raw: &Value<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let out = PyDict::new(raw.py());
    let bad = || PyValueError::new_err("tools");
    for (key, names) in raw.cast::<PyDict>().map_err(|_| bad())?.iter() {
        let id = key.extract::<&str>().map_err(|_| bad())?;
        if !(1..=18).contains(&id.len())
            || id.starts_with('0')
            || !id.bytes().all(|c| c.is_ascii_digit())
            || !names.is_instance_of::<PyList>()
            || names.len()? > maximum
        {
            return Err(bad());
        }
        let mut clean = BTreeSet::new();
        for name in names.try_iter()? {
            let name = name?.extract::<String>().map_err(|_| bad())?;
            if !(1..=128).contains(&name.len())
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_.:-".contains(&b))
            {
                return Err(bad());
            }
            clean.insert(name);
        }
        if !clean.is_empty() {
            out.set_item(key, clean.into_iter().collect::<Vec<_>>())?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_patch<'py>(
    row: &Value<'py>,
    ids: &Value<'py>,
    off: &Value<'py>,
    tools: &Value<'py>,
    on: &Value<'py>,
    key: &str,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let changes = PyDict::new(py);
    let json = py.import("json")?;
    let load = |k: &str| json.call_method1("loads", (row.get_item(k)?,));
    for (name, values) in [("ids", ids), ("off", off)] {
        if !values.is_none() {
            let list = values
                .cast::<PyList>()
                .map_err(|_| PyValueError::new_err(name))?;
            let seen = PySet::empty(py)?;
            for id in list.iter() {
                if !id.is_exact_instance_of::<PyInt>() || seen.contains(&id)? {
                    return Err(PyValueError::new_err(name));
                }
                seen.add(id)?;
            }
        }
    }
    if !ids.is_none() {
        changes.set_item("mcp_ids", json.call_method1("dumps", (ids,))?)?;
    }
    if !ids.is_none() || !off.is_none() {
        let chosen = if ids.is_none() {
            load("mcp_ids")?
        } else {
            ids.clone()
        };
        let disabled = if off.is_none() {
            load("mcp_off")?
        } else {
            off.clone()
        };
        let keep = PySet::empty(py)?;
        for value in disabled.try_iter()? {
            keep.add(value?)?;
        }
        for id in chosen.try_iter()? {
            keep.discard(id?)?;
        }
        let sorted = py.import("builtins")?.call_method1("sorted", (keep,))?;
        changes.set_item("mcp_off", json.call_method1("dumps", (sorted,))?)?;
    }
    if !tools.is_none() || !on.is_none() {
        let current = load("mcp_tools_off")?.cast_into::<PyDict>()?;
        let old = current.call_method1("pop", (key, PyDict::new(py)))?;
        let blocked = if tools.is_none() {
            current
        } else {
            tool_names(tools, maximum)?
        };
        let allowed = if on.is_none() {
            old
        } else {
            tool_names(on, maximum)?.into_any()
        };
        if allowed.is_truthy()? {
            blocked.set_item(key, allowed)?;
        }
        let packed = json.call_method("dumps", (blocked,), Some(&obj!(py, "sort_keys" => true)))?;
        changes.set_item("mcp_tools_off", packed)?;
    }
    for k in ["mcp_ids", "mcp_off", "mcp_tools_off"] {
        if let Some(value) = changes.get_item(k)? {
            if !value.eq(row.get_item(k)?)? {
                changes.set_item("web_consent", py.None())?;
                break;
            }
        }
    }
    Ok(changes)
}

#[pyfunction]
pub fn tool_state<'py>(raw: &Value<'py>, key: &str) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let py = raw.py();
    let data = py
        .import("json")?
        .call_method1("loads", (raw,))?
        .cast_into::<PyDict>()?;
    let on = data
        .call_method1("pop", (key, PyDict::new(py)))?
        .cast_into::<PyDict>()?;
    let unpack = |entries: Dict<'py>| -> PyResult<_> {
        let out = PyDict::new(py);
        for (sid, names) in entries.iter() {
            out.set_item(
                py.get_type::<PyInt>().call1((sid,))?,
                py.get_type::<PySet>().call1((names,))?,
            )?;
        }
        Ok(out)
    };
    Ok((unpack(data)?, unpack(on)?))
}

#[pyfunction]
pub fn media_source<'py>(raw: &Value<'py>, protected: bool) -> PyResult<Dict<'py>> {
    let py = raw.py();
    let source = py
        .import("json")?
        .call_method1("loads", (raw,))?
        .cast_into::<PyDict>()?;
    let out = PyDict::new(py);
    for k in ["server_id", "tool", "arguments", "voice_id"] {
        if let Some(value) = source.get_item(k)? {
            out.set_item(k, value)?;
        }
    }
    out.set_item("protected", protected)?;
    Ok(out)
}
