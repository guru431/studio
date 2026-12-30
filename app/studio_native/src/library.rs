//! Выборка из индекса одной медиатеки. Каталоги и файлы на диске здесь не открываются.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashSet;

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

#[pyfunction]
pub fn library_usage<'py>(py: Python<'py>, entries: &Dict<'py>, limit: u64) -> PyResult<Dict<'py>> {
    let mut count = 0usize;
    let mut used = 0u128;
    for (_, item) in entries.iter() {
        if let Some(size) = item.get_item("size")?.extract::<Option<u64>>()? {
            used += u128::from(size);
            count += 1;
        }
    }
    let out = PyDict::new(py);
    out.set_item("count", count)?;
    out.set_item("size", used)?;
    out.set_item("limit", limit)?;
    out.set_item("free", u128::from(limit).saturating_sub(used))?;
    Ok(out)
}

/// Expand folders in path order, retaining the order of explicitly selected files.
#[pyfunction]
pub fn library_sources<'py>(
    py: Python<'py>,
    entries: &Dict<'py>,
    ids: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let mut files = vec![];
    let result = PyDict::new(py);
    // Один упорядоченный список на весь выбор папок. Явно отмеченные файлы оставляем на своих местах.
    let mut sorted = false;
    for id in ids.try_iter()? {
        let id = id?;
        let item = entries.as_any().get_item(&id)?;
        if !item.get_item("size")?.is_none() {
            result.set_item(id, item)?;
            continue;
        }
        if !sorted {
            for (key, row) in entries.iter() {
                if !row.get_item("size")?.is_none() {
                    files.push((row.get_item("path")?.extract::<String>()?, key, row));
                }
            }
            files.sort_by(|a, b| a.0.cmp(&b.0));
            sorted = true;
        }
        let prefix = format!("{}/", item.get_item("path")?.extract::<&str>()?);
        let start = files.partition_point(|(p, _, _)| p < &prefix);
        for (path, key, row) in &files[start..] {
            if !path.starts_with(&prefix) {
                break;
            }
            result.set_item(key, row)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn library_children<'py>(
    py: Python<'py>,
    entries: &Dict<'py>,
    prefix: &str,
    limit: u64,
) -> PyResult<Dict<'py>> {
    let folders = PyList::empty(py);
    let items = PyDict::new(py);
    for (id, item) in entries.iter() {
        let path = item.get_item("path")?;
        let path = path.extract::<&str>()?;
        let size = item.get_item("size")?;
        if size.is_none() {
            let folder = PyDict::new(py);
            folder.set_item("id", &id)?;
            folder.set_item("path", path)?;
            folders.append(folder)?;
        }
        let Some(name) = path.strip_prefix(prefix).filter(|s| !s.contains('/')) else {
            continue;
        };
        let row = PyDict::new(py);
        row.set_item("id", id)?;
        row.set_item("name", name)?;
        row.update(item.cast::<PyDict>()?.as_mapping())?;
        let modified = row
            .get_item("modified")?
            .unwrap_or(item.get_item("created")?);
        row.set_item("modified", modified)?;
        row.set_item("bytes", size.extract::<Option<u64>>()?.unwrap_or_default())?;
        row.set_item("files", 0)?;
        row.set_item("folders", 0)?;
        items.set_item(name, row)?;
    }
    for (_, item) in entries.iter() {
        let path = item.get_item("path")?;
        let Some((top, _)) = path
            .extract::<&str>()?
            .strip_prefix(prefix)
            .and_then(|s| s.split_once('/'))
        else {
            continue;
        };
        let row = items.as_any().get_item(top)?;
        let size = item.get_item("size")?.extract::<Option<u64>>()?;
        let count = if size.is_some() { "files" } else { "folders" };
        row.set_item(count, row.get_item(count)?.add(1)?)?;
        row.set_item(
            "bytes",
            row.get_item("bytes")?.add(size.unwrap_or_default())?,
        )?;
        for key in ["created", "modified"] {
            if let Some(at) = item.cast::<PyDict>()?.get_item(key)? {
                if at.gt(row.get_item("modified")?)? {
                    row.set_item("modified", at)?;
                }
            }
        }
    }
    let result = library_usage(py, entries, limit)?;
    result.set_item("path", prefix.trim_end_matches('/'))?;
    result.set_item("items", items.values())?;
    result.set_item("folders", folders)?;
    Ok(result)
}

#[pyfunction]
pub fn library_selected<'py>(
    py: Python<'py>,
    entries: &Dict<'py>,
    ids: Vec<String>,
) -> PyResult<Dict<'py>> {
    let invalid = || PyValueError::new_err("selection");
    if ids.is_empty() || ids.iter().collect::<HashSet<_>>().len() != ids.len() {
        return Err(invalid());
    }
    let mut parent = None;
    let mut paths = HashSet::new();
    for id in ids {
        let item = entries.as_any().get_item(id)?;
        let path = item.get_item("path")?.extract::<String>()?;
        let prefix = path.rsplit_once('/').map_or("", |p| p.0);
        if parent.get_or_insert_with(|| prefix.to_owned()) != prefix {
            return Err(invalid());
        }
        paths.insert(path);
    }
    let mut prefix = parent.unwrap_or_default();
    if !prefix.is_empty() {
        prefix.push('/');
    }
    let result = PyDict::new(py);
    for (key, row) in entries.iter() {
        let name = row.get_item("path")?;
        let name = name.extract::<&str>()?;
        if let Some(relative) = name.strip_prefix(&prefix) {
            let end = prefix.len() + relative.find('/').unwrap_or(relative.len());
            if paths.contains(&name[..end]) {
                result.set_item(key, row)?;
            }
        }
    }
    Ok(result)
}
