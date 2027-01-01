//! Операции с деревом файлов проекта. Внешние ожидания заканчиваются до
//! начала записи, проверка прав и запись используют одно соединение.
use crate::{
    dialog_access_rules::dialog_project_visible,
    dialog_assets::{project_archive_tree, project_purge_trash},
    project_assets::{folder_depth_by, selected_rows_by},
    project_documents::{project_index_change, project_tree_insert, project_tree_read},
    project_library::project_restore_tree,
    project_tree::{project_import_by, project_name},
    sqlite::{Obj, write},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn project_entry_name<'py>(
    raw: &Obj<'py>,
    maximum: usize,
    source: bool,
    normalize: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<String> {
    let value = normalize.call1(("NFC", raw))?;
    if let Some(name) = project_name(value.extract()?, maximum, source) {
        return Ok(name);
    }
    Err(PyErr::from_value(error.call1((
        422,
        "invalid",
        "недопустимое имя файла или папки",
    ))?))
}

#[pyfunction]
pub(super) fn project_preview_access<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    item: &Obj<'py>,
    source: bool,
    handlers: Triple<'py>,
    error: &Obj<'py>,
    warning: &Obj<'py>,
) -> PyResult<Four<'py>> {
    let (asset, preview, protected) = handlers;
    let (author, mid, name, mime): Four<'py> = asset.call1((uid, pid, item))?.extract()?;
    let kind = if source {
        uid.py().None().into_bound(uid.py())
    } else {
        preview.call1((&name, mime))?
    };
    if matches!(kind.extract::<&str>(), Ok("html" | "svg"))
        && protected.call1((&author, &mid))?.is_truthy()?
    {
        return Err(PyErr::from_value(error.call1((
            409,
            "protected",
            warning,
        ))?));
    }
    Ok((author, mid, name, kind))
}

#[pyfunction]
pub(super) fn project_insert_entry<'py>(
    db: &Obj<'py>,
    location: Triple<'py>,
    name: &Obj<'py>,
    source: Triple<'py>,
    services: Triple<'py>,
    sqlite: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (uid, pid, parent) = location;
    let (uuid, clock, index) = services;
    let id = uuid.call0()?.getattr("hex")?;
    let now = clock.call0()?;
    let insert = write(db, false, || {
        project_tree_insert(
            db,
            (id.clone(), uid, pid, parent),
            name,
            &now,
            source,
            &index,
        )
    });
    if let Err(e) = insert {
        if e.is_instance(py, &sqlite.getattr("IntegrityError")?)
            && e.value(py)
                .getattr("sqlite_errorcode")?
                .eq(sqlite.getattr("SQLITE_CONSTRAINT_UNIQUE")?)?
        {
            return Err(PyErr::from_value(error.call1((
                409,
                "exists",
                "файл или папка с таким именем уже есть",
            ))?));
        }
        return Err(e);
    }
    Ok(obj!(py, "id"=>id))
}

#[pyfunction]
pub(super) fn project_readable(
    uid: &Obj<'_>,
    author: &Obj<'_>,
    mid: &Obj<'_>,
    policy: &Obj<'_>,
    protected: &Obj<'_>,
) -> PyResult<bool> {
    if uid.eq(author)? {
        return dialog_project_visible(uid, mid, policy);
    }
    Ok(!protected.call1((author, mid))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn project_entry<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    id: &Obj<'py>,
    now: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = project_tree_read(db, pid, id, &now.call0()?, false)?;
    if row.is_none() {
        return Err(PyErr::from_value(error.call1((
            404,
            "gone",
            "файл или папка не найдены",
        ))?));
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn project_selection_items<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    ids: &Obj<'py>,
    maximum: usize,
    now: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = db.py();
    let selected = selected_rows_by(ids, maximum, |id| {
        project_entry(db, pid, &id.into_bound_py_any(py)?, now, error)
    });
    match selected {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(error.call1((
            422,
            "invalid",
            e.value(py).str()?,
        ))?)),
        result => result,
    }
}

#[pyfunction]
pub(super) fn project_require_folder<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    parent: Obj<'py>,
    now: &Obj<'py>,
    mkdir: bool,
    limit: usize,
    error: &Obj<'py>,
) -> PyResult<usize> {
    let entry = |id: &Obj<'py>| project_entry(db, pid, id, now, error);
    match folder_depth_by(parent, entry, mkdir, limit) {
        Err(e) if e.is_instance_of::<PyValueError>(pid.py()) => {
            let issue = if e.value(pid.py()).str()?.eq("depth") {
                (422, "invalid", "достигнут предел вложенности папок")
            } else {
                (404, "gone", "папка не найдена")
            };
            Err(PyErr::from_value(error.call1(issue)?))
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn project_import_preview<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    limits: (i32, usize, u64),
    services: Four<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let (access, folder, normalize, now) = services;
    access.call((uid, pid), Some(&obj!(py, "write"=>true)))?;
    let parent = body.getattr("parent")?;
    let depth = folder.call1((pid, &parent))?.extract::<i32>()?;
    let files = body.getattr("files")?.try_iter()?.map(|file| {
        let file = file?;
        let path = normalize.call1(("NFC", file.getattr("path")?))?;
        Ok((path.extract::<String>()?, file.getattr("size")?))
    });
    let children = |id: Option<String>| {
        project_tree_read(db, pid, &id.into_bound_py_any(py)?, &now.call0()?, true)
    };
    let issues = project_import_by(
        py,
        files,
        parent.extract()?,
        children,
        limits.0 - depth,
        limits.1,
        limits.2,
    )?;
    Ok(obj!(py, "issues"=>issues))
}

#[pyfunction]
pub(super) fn project_restore_group<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    root: &Obj<'py>,
    handlers: Triple<'py>,
    now: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (check, deleted, error) = checks;
    check.call1((uid,))?;
    let groups = deleted.call1((uid, pid, root))?;
    let group = groups
        .try_iter()?
        .next()
        .transpose()?
        .unwrap_or_else(|| db.py().None().into_bound(db.py()));
    if !group.is_truthy()? {
        return Err(PyErr::from_value(error.call1((
            404,
            "gone",
            "запись корзины не найдена",
        ))?));
    }
    let group = group.cast::<PyList>()?;
    write(db, false, || {
        project_restore_tree(db, pid, group, root, handlers, now)
    })
}

#[pyfunction]
pub(super) fn project_recycle<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    selected: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<()> {
    let (now, require, uuid) = handlers;
    write(db, false, || {
        project_archive_tree(db, uid, pid, selected, &now.call0()?, (require, uuid))
    })
}

#[pyfunction]
pub(super) fn project_purge_expired<'py>(
    db: &Obj<'py>,
    edge: &Obj<'py>,
    expire: &Obj<'py>,
    referenced: &Obj<'py>,
    queue: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    expire.call0()?;
    write(db, false, || {
        project_purge_trash(db, edge, referenced, queue)
    })
}

#[pyfunction]
pub(super) fn project_apply_index<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    enabled: bool,
    handlers: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (check, owner, launch) = handlers;
    check.call1((uid,))?;
    owner.call1((uid, pid))?;
    write(db, false, || project_index_change(db, pid, enabled))?;
    if enabled {
        launch.call1((pid,))?;
    }
    Ok(obj!(db.py(), "enabled"=>enabled))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(project_entry, m)?)?;
    m.add_function(wrap_pyfunction!(project_readable, m)?)?;
    m.add_function(wrap_pyfunction!(project_selection_items, m)?)?;
    m.add_function(wrap_pyfunction!(project_entry_name, m)?)?;
    m.add_function(wrap_pyfunction!(project_preview_access, m)?)?;
    m.add_function(wrap_pyfunction!(project_insert_entry, m)?)?;
    m.add_function(wrap_pyfunction!(project_require_folder, m)?)?;
    m.add_function(wrap_pyfunction!(project_import_preview, m)?)?;
    m.add_function(wrap_pyfunction!(project_restore_group, m)?)?;
    m.add_function(wrap_pyfunction!(project_recycle, m)?)?;
    m.add_function(wrap_pyfunction!(project_purge_expired, m)?)?;
    m.add_function(wrap_pyfunction!(project_apply_index, m)?)?;
    Ok(())
}
