//! Уровни папок, состав ссылки и архива. Проверки доступа выполняет сервер в момент чтения.
use crate::project_catalog::{project_archive_names, project_selection};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PySet, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
fn folder_depth<'py>(
    pid: &Value<'py>,
    parent: Value<'py>,
    entry: &Value<'py>,
    mkdir: bool,
    limit: usize,
) -> PyResult<usize> {
    folder_depth_by(parent, |id| entry.call1((pid, id)), mkdir, limit)
}

pub(super) fn folder_depth_by<'py>(
    parent: Value<'py>,
    entry: impl Fn(&Value<'py>) -> PyResult<Value<'py>>,
    mkdir: bool,
    limit: usize,
) -> PyResult<usize> {
    let visited = PySet::empty(parent.py())?;
    let mut node = parent;
    while node.is_truthy()? {
        if visited.contains(&node)? {
            return Err(PyValueError::new_err("folder"));
        }
        visited.add(&node)?;
        let row = entry(&node)?;
        if !row.get_item("media_id")?.is_none() {
            return Err(PyValueError::new_err("folder"));
        }
        node = row.get_item("parent_id")?;
    }
    if mkdir && visited.len() >= limit {
        return Err(PyValueError::new_err("depth"));
    }
    Ok(visited.len())
}

#[pyfunction]
fn project_selected_rows<'py>(
    pid: &Value<'py>,
    ids: &Value<'py>,
    maximum: usize,
    entry: &Value<'py>,
) -> PyResult<List<'py>> {
    selected_rows_by(ids, maximum, |id| entry.call1((pid, id)))
}

pub(super) fn selected_rows_by<'py>(
    ids: &Value<'py>,
    maximum: usize,
    entry: impl Fn(String) -> PyResult<Value<'py>>,
) -> PyResult<List<'py>> {
    let selection = project_selection(ids, maximum, false)?
        .ok_or_else(|| PyValueError::new_err("неверный список файлов проекта"))?;
    let rows = PyList::empty(ids.py());
    let parents = PySet::empty(ids.py())?;
    for key in selection {
        let row = entry(key)?;
        parents.add(row.get_item("parent_id")?)?;
        rows.append(row)?;
    }
    if parents.len() != 1 {
        return Err(PyValueError::new_err(
            "выберите файлы и папки на одном уровне",
        ));
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn project_file_fields<'py>(
    row: &Value<'py>,
    chat: bool,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    if row.is_none() {
        return Ok(None);
    }
    let (id, name) = if chat {
        ("id", "download_name")
    } else {
        ("media_id", "name")
    };
    let mid = row.get_item(id)?;
    if mid.is_none() {
        return Ok(None);
    }
    (
        row.get_item("user_id")?,
        mid,
        row.get_item(name)?,
        row.get_item("mime")?,
    )
        .into_pyobject(row.py())
        .map(Some)
}

#[pyfunction]
pub(super) fn project_visible_items<'py>(
    items: &Value<'py>,
    owner: &Value<'py>,
    protected: &Value<'py>,
    readable: &Value<'py>,
) -> PyResult<List<'py>> {
    let entries = PyList::empty(items.py());
    for row in items.try_iter()? {
        let row = row?;
        if !row.get_item("user_id")?.eq(owner)? {
            continue;
        }
        let mid = row.get_item("media_id")?;
        if mid.is_truthy()?
            && (protected.call1((owner, &mid))?.is_truthy()?
                || !readable.call1((owner, owner, &mid))?.is_truthy()?)
        {
            continue;
        }
        entries.append((row.get_item("id")?, row.get_item("name")?, mid))?;
    }
    Ok(entries)
}

#[pyfunction]
pub(super) fn project_archive_chat(
    entries: &List<'_>,
    rows: &List<'_>,
    root: Option<bool>,
    limit: usize,
    assets: &Value<'_>,
    require: &Value<'_>,
    asset: &Value<'_>,
) -> PyResult<bool> {
    for row in rows {
        if row.get_item("protected")?.is_truthy()? {
            return Ok(false);
        }
    }
    // Отдельное выделение уже прошло project_chat_selection. Его имена остаются в корне.
    let names = if let Some(root) = root {
        project_archive_names(entries, rows, root, limit)?
    } else {
        crate::archive::media_names(rows)?
    };
    for (name, row) in names.into_iter().zip(rows.iter()) {
        let mid = row.get_item("id")?;
        require.call1((row.get_item("user_id")?, &mid))?;
        entries.append((
            name,
            asset.call1((assets, &row, mid))?,
            row.get_item("created")?,
        ))?;
    }
    Ok(true)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(folder_depth, m)?)?;
    m.add_function(wrap_pyfunction!(project_selected_rows, m)?)?;
    m.add_function(wrap_pyfunction!(project_file_fields, m)?)?;
    m.add_function(wrap_pyfunction!(project_visible_items, m)?)?;
    m.add_function(wrap_pyfunction!(project_archive_chat, m)?)?;
    Ok(())
}
