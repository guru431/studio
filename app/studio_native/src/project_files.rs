//! Выборка из разрешённых проектных файлов и очередь сообщений владельца.
use crate::schema::{at, items};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
use std::collections::{HashMap, HashSet};

type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn unsent_messages<'py>(
    data: &Value<'py>,
    user_id: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = data.py();
    let result = PyList::empty(py);
    for item in items(Some(data.clone())).take(200) {
        if let Some(actor) = at(&item, &["actor"]) {
            if !actor.eq(user_id)? {
                continue;
            }
        }
        let Some(id) = at(&item, &["id"]).filter(|v| {
            v.extract::<&str>().is_ok_and(|s| {
                s.len() == 16
                    && s.bytes()
                        .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            })
        }) else {
            continue;
        };
        let text = |key| at(&item, &[key]).filter(|v| v.extract::<&str>().is_ok());
        let Some(body) = text("text") else { continue };
        let row = obj!(py, "id" => id, "text" => body);
        if let (Some(version), Some(input)) = (
            at(&item, &["version"]).filter(|v| v.is_exact_instance_of::<PyInt>()),
            text("input_text"),
        ) {
            row.set_item("input_text", input)?;
            row.set_item("version", version)?;
        }
        if at(&item, &["uncertain"]).is_some_and(|v| v.is(PyBool::new(py, true))) {
            row.set_item("uncertain", true)?;
        }
        if let Some(n) = at(&item, &["attachments"])
            .filter(|v| v.is_exact_instance_of::<PyInt>())
            .and_then(|v| v.extract::<u8>().ok())
            .filter(|n| (1..=200).contains(n))
        {
            row.set_item("attachments", n)?;
        }
        result.append(row)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn selected_files<'py>(
    entries: &Value<'py>,
    paths: &Value<'py>,
    maximum: u64,
) -> PyResult<Bound<'py, PyDict>> {
    let invalid = || PyValueError::new_err(());
    let paths = paths.cast::<PyList>().map_err(|_| invalid())?;
    if !(1..=300).contains(&paths.len()) {
        return Err(invalid());
    }
    let mut keys = HashMap::<String, HashSet<String>>::new();
    for path in paths {
        let name = path.extract::<String>().map_err(|_| invalid())?;
        if name.is_empty() {
            return Err(invalid());
        }
        keys.entry(name.trim_end_matches('/').to_owned())
            .or_default()
            .insert(name);
    }
    let mut wanted = keys.keys().cloned().collect::<HashSet<_>>();
    let result = PyDict::new(paths.py());
    let mut remaining = maximum;
    for pair in entries.try_iter()? {
        let pair = pair?;
        let name = pair.get_item(0)?.extract::<String>()?;
        let mut matched = false;
        for (i, _) in name.match_indices('/') {
            let prefix = &name[..i];
            if keys.contains_key(prefix) {
                wanted.remove(prefix);
                matched = true;
            }
        }
        if let Some(variants) = keys.get(&name) {
            if variants.contains(&name) {
                if variants.len() == 1 {
                    wanted.remove(&name);
                }
                matched = true;
            }
        }
        if matched {
            let row = pair.get_item(1)?;
            let size = row.get_item("size")?.extract::<u64>()?;
            if size > remaining || result.len() >= 300 {
                return Err(invalid());
            }
            remaining -= size;
            result.set_item(name, row.get_item("media_id")?)?;
        }
    }
    if !wanted.is_empty() {
        return Err(invalid());
    }
    Ok(result)
}

#[pyfunction]
pub fn project_listing<'py>(
    entries: &Value<'py>,
    mask: &Value<'py>,
    path: &str,
) -> PyResult<Bound<'py, PyList>> {
    if !mask.is_instance_of::<PyString>() || mask.len()? > 180 {
        return Err(PyValueError::new_err(()));
    }
    let py = entries.py();
    let mask = mask.call_method0("casefold")?;
    let matcher = py.import("fnmatch")?.getattr("fnmatchcase")?;
    let prefix = if path.is_empty() {
        String::new()
    } else {
        format!("{path}/")
    };
    let out = PyList::empty(py);
    for pair in entries.try_iter()? {
        let pair = pair?;
        let name = pair.get_item(0)?;
        if !name.extract::<&str>()?.starts_with(&prefix) {
            continue;
        }
        let row = pair.get_item(1)?;
        let base = row.get_item("name")?.call_method0("casefold")?;
        if matcher.call1((base, &mask))?.is_truthy()? {
            out.append(obj!(py, "path" => name, "size" => row.get_item("size")?))?;
            if out.len() == 300 {
                break;
            }
        }
    }
    Ok(out)
}
