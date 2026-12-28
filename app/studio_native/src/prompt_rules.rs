//! Версии шаблонов оператора, оглавление справки и локальные импорты PWA.
use crate::assets::static_imports;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};

pub(super) fn valid_version(s: &str) -> bool {
    s.len() == 8 && s.bytes().all(|b| b.is_ascii_digit())
}

#[pyfunction]
pub fn prompt_version(version: &Bound<'_, PyAny>) -> PyResult<String> {
    if version.is_none() {
        return Ok("current".into());
    }
    if !version.is_instance_of::<PyString>() {
        return Err(PyTypeError::new_err("expected a string version"));
    }
    version
        .extract::<&str>()
        .ok()
        .filter(|s| valid_version(s))
        .map(str::to_owned)
        .ok_or_else(|| PyValueError::new_err("invalid version"))
}

#[pyfunction]
pub fn prompt_history(names: Vec<String>) -> PyResult<(Vec<String>, String)> {
    // Пути отобраны glob и отсортированы на стороне файловой системы.
    let mut history = Vec::with_capacity(names.len());
    for name in &names {
        let version = name.split('.').nth(1).unwrap_or_default();
        if !valid_version(version) {
            return Err(PyValueError::new_err("invalid version"));
        }
        history.push(version.to_owned());
    }
    let next = history.last().map_or(1, |s| s.parse::<u32>().unwrap() + 1);
    Ok((history, format!("{next:08}")))
}

#[pyfunction]
pub fn prompt_fields(fields: Vec<String>, required: Vec<String>) -> String {
    fields
        .into_iter()
        .map(|mut field| {
            if required.contains(&field) {
                field.push('*');
            }
            field
        })
        .collect::<Vec<_>>()
        .join(" ")
}

#[pyfunction]
pub fn guide_name<'py>(item: &Bound<'py, PyDict>, limit: isize) -> PyResult<Bound<'py, PyAny>> {
    let cut = PySlice::new(item.py(), 0, limit, 1);
    for key in ["title", "name"] {
        let Some(value) = item
            .get_item(key)?
            .filter(|v| v.is_instance_of::<PyString>())
        else {
            continue;
        };
        let stripped = value.call_method0("strip")?;
        if !stripped.is_truthy()? {
            continue;
        }
        // Категории печатных символов должны соответствовать версии Unicode интерпретатора.
        if value.call_method0("isprintable")?.is_truthy()? {
            return stripped.get_item(cut);
        }
        let mut clean = String::new();
        for ch in value.try_iter()? {
            let ch = ch?;
            if ch.call_method0("isprintable")?.is_truthy()? {
                clean.push_str(ch.extract::<&str>()?);
            }
        }
        return PyString::new(item.py(), clean.trim()).get_item(cut);
    }
    item.as_any().get_item("uri")?.get_item(cut)
}

#[pyfunction]
pub fn guide_index<'py>(
    py: Python<'py>,
    titles: Vec<Bound<'py, PyAny>>,
    servers: Vec<Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyDict>> {
    let sections = PyList::empty(py);
    for (i, title) in titles.into_iter().enumerate() {
        sections.append(obj!(py, "id" => format!("s{}", i+1), "title" => title))?;
    }
    let listed = servers
        .into_iter()
        .filter(|s| !s.is_none())
        .collect::<Vec<_>>();
    Ok(obj!(py, "studio" => obj!(py, "sections" => sections), "servers" => listed))
}

#[pyfunction]
pub fn static_targets(source: &str) -> Vec<(bool, String)> {
    static_imports(source)
        .into_iter()
        .filter_map(|target| {
            if target.starts_with('.') {
                Some((false, target))
            } else {
                target
                    .strip_prefix("/static/")
                    .map(|path| (true, path.to_owned()))
            }
        })
        .collect()
}
