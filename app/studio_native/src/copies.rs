//! Сопоставление каталогов копий. Ключи имён вычисляются сервером по его правилам.
use crate::{
    computers::text,
    events::project_id,
    schema::{at, items},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Groups<'py> = (Dict<'py>, Dict<'py>, Dict<'py>);

fn bad() -> PyErr {
    PyValueError::new_err("project")
}
fn identifier(row: &Value<'_>, k: &str) -> Option<String> {
    text(row, k).filter(|s| project_id(s))
}
fn label<'py>(row: &Value<'py>, k: &str, limit: usize) -> Option<Value<'py>> {
    at(row, &[k]).filter(|v| {
        v.is_instance_of::<PyString>() && v.len().is_ok_and(|n| (1..=limit).contains(&n))
    })
}

#[pyfunction]
pub fn copy_computers<'py>(rows: &Value<'py>, without: i64) -> PyResult<List<'py>> {
    let names = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if !row.get_item("agent")?.eq(without)? {
            names.set_item(row.get_item("computer")?, rows.py().None())?;
        }
    }
    Ok(names.keys())
}

#[pyfunction]
pub fn copy_groups<'py>(copies: &Value<'py>) -> PyResult<Groups<'py>> {
    let py = copies.py();
    let (folders, projects, names) = (PyDict::new(py), PyDict::new(py), PyDict::new(py));
    for row in copies.try_iter()? {
        let row = row?;
        let aid = row.get_item("agent")?;
        let grp = row.get_item("grp")?;
        let root = row.get_item("root")?;
        let project = row.get_item("project")?;
        if !root.is_none() {
            folders.set_item((&aid, root, row.get_item("name_key")?), &grp)?;
        }
        if !project.is_none() {
            projects.set_item((&aid, project), &grp)?;
        }
        if !names.contains(&grp)? {
            names.set_item(&grp, PyList::empty(py))?;
        }
        names
            .as_any()
            .get_item(grp)?
            .cast::<PyList>()?
            .append(row)?;
    }
    Ok((folders, projects, names))
}

#[pyfunction]
pub fn copy_identity<'py>(data: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    let name = label(data, "name", 120).ok_or_else(bad)?;
    if at(data, &["root"]).is_none_or(|v| v.is_none()) {
        return Ok(None);
    }
    let root = identifier(data, "root").ok_or_else(bad)?;
    let folder = label(data, "folder", 4096).ok_or_else(bad)?;
    Ok(Some(
        obj!(data.py(), "root" => root, "name" => name, "folder" => folder),
    ))
}

#[pyfunction]
pub fn copy_candidates<'py>(
    data: &Value<'py>,
    aid: i64,
    groups: Groups<'py>,
    shared: &Value<'py>,
    own: &Value<'py>,
    name_key: &Value<'py>,
) -> PyResult<List<'py>> {
    let (folders, projects, names) = groups;
    let out = PyList::empty(data.py());
    for item in items(at(data, &["items"])).take(100) {
        let Some(pid) = identifier(&item, "pid") else {
            continue;
        };
        let Some(root) = identifier(&item, "root") else {
            continue;
        };
        let Some(name) = label(&item, "name", 120) else {
            continue;
        };
        let Some(folder) = label(&item, "folder", 4096) else {
            continue;
        };
        let Some(reason) =
            text(&item, "match").filter(|s| matches!(s.as_str(), "repository" | "name"))
        else {
            continue;
        };
        let key = name_key.call1((&name,))?;
        let group = folders
            .get_item((aid, &root, key))?
            .filter(|v| v.is_truthy().unwrap_or(false))
            .or(projects.get_item((aid, &pid))?);
        if shared.contains((aid, &pid))?
            || group.as_ref().is_some_and(|g| g.eq(own).unwrap_or(false))
        {
            continue;
        }
        let result =
            obj!(data.py(), "root" => root, "name" => name, "folder" => folder, "match" => reason);
        if let Some(grp) = group {
            result.set_item(
                "grouped",
                copy_computers(&names.as_any().get_item(grp)?, aid)?,
            )?;
        }
        out.append(result)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn copy_catalog<'py>(data: &Value<'py>) -> PyResult<(Dict<'py>, bool)> {
    let raw = at(data, &["items"]).ok_or_else(bad)?;
    let rows = raw.cast::<PyList>().map_err(|_| bad())?;
    let out = PyDict::new(data.py());
    for row in rows {
        out.set_item(identifier(&row, "pid").ok_or_else(bad)?, row)?;
    }
    Ok((
        out,
        at(data, &["complete"])
            .is_none_or(|v| v.is_exact_instance_of::<PyBool>() && v.is_truthy().unwrap_or(false)),
    ))
}

#[pyfunction]
pub fn copy_state<'py>(
    project: &Value<'py>,
    place: &Value<'py>,
    inventory: &Value<'py>,
    path: &Value<'py>,
) -> PyResult<String> {
    if let Ok(status) = inventory.extract::<String>() {
        return Ok(status);
    }
    if at(place, &["reenter"]).is_some_and(|v| v.is_truthy().unwrap_or(false)) {
        return Ok("unknown".into());
    }
    let catalog = inventory.get_item(0)?.cast_into::<PyDict>()?;
    let current = catalog.get_item(project)?;
    let name = place.get_item("name")?;
    let folder = place.get_item("folder")?;
    if name.is_truthy()? && folder.is_truthy()? {
        let normalize =
            |v: Value<'py>| path.call_method1("normcase", (path.call_method1("normpath", (v,))?,));
        let expected = normalize(path.call_method1("join", (folder, name))?)?;
        if let Some(row) = current {
            if at(&row, &["dir"]).is_none_or(|v| !v.is_instance_of::<PyString>()) {
                return Ok("present".into());
            }
        }
        for (_, row) in catalog.iter() {
            if let Some(actual) = at(&row, &["dir"]).filter(|v| v.is_instance_of::<PyString>()) {
                if normalize(actual)?.eq(&expected)? {
                    return Ok("present".into());
                }
            }
        }
    } else if current.is_some() {
        return Ok("present".into());
    } else if project.is_none() {
        return Ok("unknown".into());
    }
    Ok(if inventory.get_item(1)?.is_truthy()? {
        "missing"
    } else {
        "partial"
    }
    .into())
}
