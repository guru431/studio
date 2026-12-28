//! Проекты, галерея MCP и итоговая опись выгрузки учётки.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use std::collections::HashSet;

#[pyfunction]
pub fn takeout_project<'py>(
    uid: i64,
    project: &Value<'py>,
    entries: &Value<'py>,
    files: &Value<'py>,
    memory_on: bool,
    memory: &Value<'py>,
) -> PyResult<Dict<'py>> {
    filtered_project(uid, project, entries, files, memory_on, memory, None)
}

pub(super) fn filtered_project<'py>(
    uid: i64,
    project: &Value<'py>,
    entries: &Value<'py>,
    files: &Value<'py>,
    memory_on: bool,
    memory: &Value<'py>,
    protected: Option<&Value<'py>>,
) -> PyResult<Dict<'py>> {
    let py = project.py();
    let own = project.get_item("user_id")?.eq(uid)?;
    let card = if own {
        let d = PyDict::new(py);
        for key in ["id", "name", "description", "context", "memory_on", "inbox"] {
            d.set_item(key, project.get_item(key)?)?;
        }
        d
    } else {
        obj!(py,"id"=>project.get_item("id")?,"name"=>"","shared"=>true)
    };
    let rows = PyList::empty(py);
    for row in entries.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        let item = obj!(py,"id"=>&id,"parent_id"=>row.get_item("parent_id")?);
        if !row.get_item("user_id")?.eq(uid)? {
            item.set_item("name", format!("folder-{id}"))?;
            item.set_item("file", py.None())?;
        } else {
            if let Some(check) = protected {
                if check.call1((uid, row.get_item("media_id")?))?.is_truthy()? {
                    continue;
                }
            }
            item.set_item("name", row.get_item("name")?)?;
            item.set_item("source_section", row.get_item("source_section")?)?;
            // У ExportFiles.get есть собственная проверка защиты и регистрация чтения.
            item.set_item(
                "file",
                files.call_method1("get", (row.get_item("media_id")?,))?,
            )?;
        }
        rows.append(item)?;
    }
    card.set_item("memory_on", own && memory_on)?;
    if own && !project.get_item("inbox")?.is_truthy()? {
        card.set_item("memory", memory)?;
    } else {
        card.set_item("memory", PyList::empty(py))?;
    }
    card.set_item("files", rows)?;
    Ok(card)
}

#[pyfunction]
pub fn takeout_gallery<'py>(
    page: &Value<'py>,
    files: &Value<'py>,
    collect: &Value<'py>,
    columns: Vec<String>,
) -> PyResult<(List<'py>, Bound<'py, PySet>)> {
    let py = page.py();
    let items = PyList::empty(py);
    let sources = PySet::empty(py)?;
    let get = files.getattr("get")?;
    let fields = columns
        .iter()
        .skip(1)
        .map(|name| {
            (
                name,
                format!("{}_file", name.strip_suffix("_media_id").unwrap_or(name)),
            )
        })
        .collect::<Vec<_>>();
    for row in page.try_iter()? {
        let row = row?;
        let mid = row.get_item("media_id")?;
        let file = get.call1((&mid,))?;
        if mid.is_truthy()? && file.is_none() {
            continue;
        }
        let item = collect.call1((&row,))?.cast::<PyDict>()?.copy()?;
        item.set_item("file", file)?;
        for (column, label) in &fields {
            let data = get.call1((row.get_item(column.as_str())?,))?;
            item.set_item(label, &data)?;
            if data.is_none() {
                item.set_item(column.as_str(), py.None())?;
            }
        }
        items.append(item)?;
        sources.add(row.get_item("server_id")?)?;
    }
    Ok((items, sources))
}

#[pyfunction]
pub fn takeout_tree<'py>(projects: &Value<'py>) -> PyResult<Dict<'py>> {
    let (mut count, mut folders, mut files) = (0usize, 0usize, 0usize);
    for project in projects.try_iter()? {
        count += 1;
        for item in project?.get_item("files")?.try_iter()? {
            if item?.get_item("file")?.is_truthy()? {
                files += 1;
            } else {
                folders += 1;
            }
        }
    }
    Ok(obj!(projects.py(),"projects"=>count,"folders"=>folders,"files"=>files))
}

#[pyfunction]
pub fn takeout_media_entry<'py>(
    row: &Value<'py>,
    path: &Value<'py>,
    size: u64,
    digest: &str,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(row.py(),"path"=>path,"media_id"=>row.get_item("id")?,"mime"=>row.get_item("mime")?,"size"=>size,
 "sha256"=>digest,"download_name"=>row.get_item("download_name")?,"created"=>row.get_item("created")?),
    )
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub fn takeout_manifest<'py>(
    version: i64,
    now: &Value<'py>,
    user: &Dict<'py>,
    sections: &Bound<'py, PyTuple>,
    counts: &Dict<'py>,
    listed: &List<'py>,
    entries: &List<'py>,
    missing: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let counts = counts.copy()?;
    counts.set_item("files", listed.len())?;
    let mut ids = missing
        .try_iter()?
        .map(|v| v?.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    ids.sort_unstable();
    Ok(
        obj!(now.py(),"format"=>"studio-export","version"=>1,"created"=>now,"schema"=>version,"user"=>user,
 "sections"=>sections.to_list(),"counts"=>counts,"files"=>listed,"entries"=>entries,"missing"=>ids),
    )
}

#[pyfunction]
pub fn export_limits(
    exports: &Dict<'_>,
    uid: Option<i64>,
    now: f64,
    ttl: f64,
    keep: usize,
) -> PyResult<()> {
    let mut remove = Vec::new();
    for (key, row) in exports {
        let select = match uid {
            Some(owner) => row.get_item(0)?.eq(owner)?,
            None => now - row.get_item(2)?.extract::<f64>()? > ttl,
        };
        if select {
            remove.push(key);
        }
    }
    if uid.is_some() {
        remove.truncate(remove.len().saturating_sub(keep));
    }
    for key in remove {
        exports.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub fn export_options<'py>(
    requested: Vec<String>,
    sections: &Bound<'py, PyTuple>,
) -> PyResult<Bound<'py, PyTuple>> {
    let names: HashSet<_> = requested.into_iter().collect();
    let mut chosen = Vec::new();
    for section in sections {
        if names.contains(section.extract::<&str>()?) {
            chosen.push(section);
        }
    }
    if names.is_empty() || names.len() != chosen.len() {
        return Err(PyValueError::new_err("sections"));
    }
    PyTuple::new(sections.py(), chosen)
}
