//! Настройки моста и привязка записей choices.json к проекту.
//! Адаптер держит замок на весь цикл чтения, изменения и атомарной записи.
use crate::values::{field, refused};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PySet, PyString};

fn nonnegative(v: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(v.is_exact_instance_of::<PyInt>() && v.ge(0)?)
}

fn roots_ok(v: &Bound<'_, PyAny>) -> PyResult<bool> {
    let Ok(items) = v.cast::<PyList>() else {
        return Ok(false);
    };
    for item in items.iter() {
        if !item.is_instance_of::<PyString>() || !item.call_method0("strip")?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
fn bridge_config<'py>(raw: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let bad = || PyValueError::new_err("поля");
    let obj = raw.cast::<PyDict>().map_err(|_| bad())?;
    let out = PyDict::new(raw.py());
    for (key, v) in obj.iter() {
        let ok = match key.extract::<&str>() {
            Ok("url" | "name" | "projects_root" | "projects_legacy_root" | "login") => {
                v.is_instance_of::<PyString>()
            }
            Ok("autostart" | "desktop_enabled") => v.is_exact_instance_of::<PyBool>(),
            Ok("projects_roots") => roots_ok(&v)?,
            Ok("project_namespaces") => v.cast::<PyDict>().is_ok_and(|d| {
                d.iter()
                    .all(|(k, s)| k.is_instance_of::<PyString>() && s.is_instance_of::<PyString>())
            }),
            Ok("theme") => matches!(v.extract::<&str>(), Ok("auto" | "light" | "dark")),
            Ok("max_turns") => v.is_exact_instance_of::<PyInt>() && v.ge(1)?,
            Ok("max_turns_revision") => nonnegative(&v)?,
            Ok("agent_id") => v.is_none() || v.is_exact_instance_of::<PyInt>(),
            _ => continue,
        };
        if !ok {
            return Err(bad());
        }
        out.set_item(key, v)?;
    }
    if !out.contains("max_turns_revision")? {
        out.set_item("max_turns_revision", 0)?;
    }
    Ok(out)
}

#[pyfunction]
fn project_roots<'py>(roots: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let py = roots.py();
    let path = py.import("os")?.getattr("path")?;
    let seen = PySet::empty(py)?;
    let unique = PyList::empty(py);
    for root in roots.try_iter()? {
        let root = root?.call_method0("strip")?;
        if !root.is_truthy()? {
            continue;
        }
        let real = path.call_method1("realpath", (path.call_method1("normpath", (root,))?,))?;
        let key = path.call_method1("normcase", (&real,))?;
        if key.is_truthy()? && !seen.contains(&key)? {
            seen.add(key)?;
            unique.append(real)?;
        }
    }
    Ok(unique)
}

#[pyfunction]
fn code_sizes<'py>(raw: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let sizes = PyDict::new(raw.py());
    if let Ok(data) = raw.cast::<PyDict>() {
        for (k, v) in data.iter() {
            if nonnegative(&v)? {
                sizes.set_item(k, v)?;
            }
        }
    }
    Ok(sizes)
}

// Свежая запись всегда в конце. Не меняем порядок остальных записей.
fn replace(
    data: &Bound<'_, PyDict>,
    key: &Bound<'_, PyAny>,
    item: &Bound<'_, PyAny>,
    max: usize,
) -> PyResult<()> {
    if data.contains(key)? {
        data.del_item(key)?;
    }
    data.set_item(key, item)?;
    if data.len() > max {
        for old in data.keys().iter().take(data.len() - max) {
            data.del_item(old)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn remember_size(
    sizes: &Bound<'_, PyDict>,
    key: &Bound<'_, PyAny>,
    size: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    if sizes
        .get_item(key)?
        .is_some_and(|v| v.eq(size).unwrap_or(false))
    {
        return Ok(false);
    }
    replace(sizes, key, size, 2048)?;
    Ok(true)
}

#[pyfunction]
fn scoped_choice<'py>(
    data: &Bound<'py, PyDict>,
    chat: &Bound<'py, PyAny>,
    project: &Bound<'py, PyAny>,
    shared: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let py = data.py();
    let Some(item) = data
        .get_item(chat)?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    else {
        return Ok(PyDict::new(py));
    };
    if !project.is_none() {
        let owner = field(&item, "project")?;
        if !owner.is_none() && !owner.eq(project)? {
            return Err(refused(py, "not_found", ""));
        }
        if shared && !owner.is_truthy()? {
            return Err(refused(py, "closed", ""));
        }
    }
    item.copy()
}

#[pyfunction]
fn update_choice<'py>(
    data: &Bound<'py, PyDict>,
    chat: &Bound<'py, PyAny>,
    values: &Bound<'py, PyDict>,
    max: usize,
    project: &Bound<'py, PyAny>,
    shared: bool,
) -> PyResult<()> {
    let item = scoped_choice(data, chat, project, shared)?;
    item.update(values.as_mapping())?;
    if project.is_truthy()? {
        item.set_item("project", project)?;
    }
    replace(data, chat, &item, max)
}

#[pyfunction]
fn session_time<'py>(
    data: &Bound<'py, PyDict>,
    chat: &Bound<'py, PyAny>,
    turn_ms: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    if let Some(item) = data
        .get_item(chat)?
        .and_then(|v| v.cast_into::<PyDict>().ok())
        && let Some(prev) = item.get_item("session_ms")?
        && nonnegative(&prev)?
    {
        return prev.add(turn_ms);
    }
    Ok(turn_ms.clone())
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_config, m)?)?;
    m.add_function(wrap_pyfunction!(project_roots, m)?)?;
    m.add_function(wrap_pyfunction!(code_sizes, m)?)?;
    m.add_function(wrap_pyfunction!(remember_size, m)?)?;
    m.add_function(wrap_pyfunction!(scoped_choice, m)?)?;
    m.add_function(wrap_pyfunction!(update_choice, m)?)?;
    m.add_function(wrap_pyfunction!(session_time, m)?)
}
