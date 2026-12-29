//! Результаты поиска моста и обход выбранных папок без доступа к диску.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PySlice, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::{
    archive::ArchiveNames,
    events::valid_path,
    schema::{at, items},
};
use pyo3::exceptions::PyOverflowError;
use std::collections::HashSet;
fn bad() -> PyErr {
    PyValueError::new_err("bridge")
}
fn path_error() -> PyErr {
    PyValueError::new_err("path")
}

fn page<'py>(data: &Value<'py>, rows: List<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let yes = |k| at(data, &[k]).is_some_and(|v| v.is(PyBool::new(py, true)));
    Ok(obj!(py,"items"=>rows,"complete"=>yes("complete"),"more"=>yes("more")))
}

#[pyfunction]
pub fn path_suggestions<'py>(data: &Value<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let rows = PyList::empty(data.py());
    let names = at(data, &["items"])
        .and_then(|v| v.cast_into::<PyList>().ok())
        .ok_or_else(bad)?;
    for name in names.iter().take(50) {
        if name.is_instance_of::<PyString>() && name.len()? <= maximum {
            rows.append(name)?;
        }
    }
    page(data, rows)
}

#[pyfunction]
pub fn path_search<'py>(data: &Value<'py>, path: &str, maximum: usize) -> PyResult<Dict<'py>> {
    let py = data.py();
    let rows = PyList::empty(py);
    let prefix = format!("{path}/");
    let snippet = PySlice::new(py, 0, 400, 1);
    for row in items(at(data, &["items"])).take(100) {
        let Some(name) = at(&row, &["path"]) else {
            continue;
        };
        let Ok(s) = name.extract::<&str>() else {
            continue;
        };
        if s.is_empty() || (!path.is_empty() && !s.starts_with(&prefix)) || !valid_path(s, maximum)
        {
            continue;
        }
        let Some(line) = at(&row, &["line"]).filter(|v| v.is_exact_instance_of::<PyInt>()) else {
            continue;
        };
        let Some(text) = at(&row, &["text"]).filter(|v| v.is_instance_of::<PyString>()) else {
            continue;
        };
        if line.ge(1)? {
            rows.append(obj!(py,"path"=>name,"line"=>line,"text"=>text.get_item(&snippet)?))?;
        }
    }
    page(data, rows)
}

#[pyfunction]
pub fn bridge_strings<'py>(data: &Dict<'py>, names: &Bound<'py, PyTuple>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(data.py());
    for name in names {
        let value = data
            .get_item(&name)?
            .filter(|v| v.is_instance_of::<PyString>())
            .ok_or_else(bad)?;
        out.set_item(name, value)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn git_comparison<'py>(data: &Dict<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let out = bridge_strings(data, &PyTuple::new(data.py(), ["before", "after"])?)?;
    let exists = data
        .get_item("exists")?
        .filter(|v| v.is_exact_instance_of::<PyBool>())
        .ok_or_else(bad)?;
    for (_, v) in &out {
        let len = match v.extract::<&str>() {
            Ok(s) => s.len(),
            Err(_) => v
                .call_method1("encode", ("utf-8", "surrogatepass"))?
                .len()?,
        };
        if len > maximum {
            return Err(bad());
        }
    }
    out.set_item("exists", exists)?;
    Ok(out)
}

type Entry = (String, String, bool);
#[pyclass]
pub struct FolderArchive {
    pending: Vec<Entry>,
    count: usize,
    maximum: usize,
    limit: usize,
}

fn entry_name(names: &mut ArchiveNames, name: &str) -> String {
    // Двоеточие Windows трактует как диск или поток файла.
    names.media(name.replace(':', "_").trim_end_matches([' ', '.']))
}

#[pymethods]
impl FolderArchive {
    #[new]
    pub(super) fn new(
        paths: Vec<String>,
        directories: Vec<String>,
        maximum: usize,
        limit: usize,
    ) -> PyResult<Self> {
        let directories: HashSet<_> = directories.into_iter().collect();
        let mut used = HashSet::new();
        let mut names = ArchiveNames::default();
        let mut pending = Vec::new();
        let parent = |p: &str| p.rsplit_once('/').map_or("", |x| x.0).to_owned();
        let root = parent(paths.first().ok_or_else(path_error)?);
        for path in paths {
            if path.is_empty() || !valid_path(&path, maximum) || parent(&path) != root {
                return Err(path_error());
            }
            if !used.insert(path.clone()) {
                continue;
            }
            let directory = directories.contains(&path);
            let name = entry_name(&mut names, path.rsplit('/').next().unwrap_or_default());
            pending.push((path, name, directory));
        }
        if !directories.is_subset(&used) {
            return Err(path_error());
        }
        pending.reverse();
        Ok(Self {
            count: pending.len(),
            pending,
            maximum,
            limit,
        })
    }

    pub(super) fn pop(&mut self) -> Option<Entry> {
        self.pending.pop()
    }

    pub(super) fn expand(&mut self, path: &str, name: &str, listing: &Value<'_>) -> PyResult<()> {
        let children = at(listing, &["items"])
            .and_then(|v| v.cast_into::<PyList>().ok())
            .ok_or_else(bad)?;
        if at(listing, &["truncated"]).is_some_and(|v| v.is_truthy().unwrap_or(false))
            || children.len() > self.limit.saturating_sub(self.count)
        {
            return Err(PyOverflowError::new_err("entries"));
        }
        let mut names = ArchiveNames::default();
        let mut entries = Vec::with_capacity(children.len());
        for child in children {
            let label = at(&child, &["name"])
                .filter(|v| v.is_instance_of::<PyString>())
                .ok_or_else(bad)?;
            let dir = at(&child, &["dir"])
                .and_then(|v| v.extract::<bool>().ok())
                .ok_or_else(bad)?;
            if label.len()? == 0 || label.contains("/")? {
                return Err(bad());
            }
            let label = label.extract::<&str>().map_err(|_| path_error())?;
            let file = format!("{path}/{label}");
            let short = entry_name(&mut names, label);
            entries.push((file, format!("{name}/{short}"), dir));
        }
        if entries
            .iter()
            .any(|entry| !valid_path(&entry.0, self.maximum))
        {
            return Err(path_error());
        }
        self.count += entries.len();
        self.pending.extend(entries.into_iter().rev());
        Ok(())
    }
}
