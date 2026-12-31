//! Транзакция медиа, сроки жизни файлов в работе, сохранение и выдача из медиатеки.
use crate::{
    media_inventory::media_headers,
    media_ledger::media_assign,
    media_records::{library_destination, library_item},
    media_staging::library_edit,
    media_stream::{media_cleanup_paths, media_delivery_mime, media_parts},
    spool_io::{media_discard, media_save_parts},
    sqlite::Obj as V,
    stream_digests::stream_zip_sums,
};
use pyo3::exceptions::{PyKeyError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Quad<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);
type Publication<'py> = (
    V<'py>,
    bool,
    V<'py>,
    String,
    Option<V<'py>>,
    V<'py>,
    V<'py>,
    V<'py>,
);

#[pyfunction]
fn media_commit_record<'py>(
    db: &V<'py>,
    transaction: &V<'py>,
    identity: Triple<'py>,
    record: Quad<'py>,
    actions: Triple<'py>,
) -> PyResult<()> {
    let py = db.py();
    let (mid, uid, rel) = identity;
    let (check, now, queue) = actions;
    // Если BEGIN отклонён, не пишем в унаследованную транзакцию.
    transaction.call_method0("__enter__")?;
    let write = || -> PyResult<()> {
        check.call1((&uid,))?;
        media_assign(db, &mid, &uid, &rel, record, &now.call0()?)
    };
    let result = match write() {
        Ok(()) => transaction
            .call_method1("__exit__", (py.None(), py.None(), py.None()))
            .map(|_| ()),
        Err(e) => transaction
            .call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))
            .and(Err(e)),
    };
    if result.is_err() {
        queue.call1((uid, PyList::new(py, [(mid, rel)])?))?;
    }
    result
}

#[pyfunction]
pub(super) fn media_begin_write<'py>(
    uid: i64,
    mime: &V<'py>,
    saving: &V<'py>,
    plan: &V<'py>,
    queue: &V<'py>,
) -> PyResult<V<'py>> {
    let row = plan.call1((uid, mime))?;
    queue.call1((uid, PyList::new(plan.py(), [&row])?))?;
    saving.call_method1("add", (row.get_item(0)?,))?;
    Ok(row)
}

#[pyfunction]
pub(super) fn media_track_writer(writers: &V<'_>, task: &V<'_>) -> PyResult<()> {
    writers.call_method1("add", (task,))?;
    task.call_method1("add_done_callback", (writers.getattr("discard")?,))?;
    Ok(())
}

#[pyclass]
struct WrittenPath {
    saving: Py<PyAny>,
    mid: Py<PyAny>,
}

#[pymethods]
impl WrittenPath {
    fn __call__(&self, task: &V<'_>) -> PyResult<()> {
        let py = task.py();
        self.saving
            .bind(py)
            .call_method1("discard", (self.mid.bind(py),))?;
        Ok(())
    }
}

#[pyfunction]
pub(super) fn media_release_writer(saving: &V<'_>, mid: &V<'_>, task: &V<'_>) -> PyResult<()> {
    if task.call_method0("done")?.is_truthy()? {
        saving.call_method1("discard", (mid,))?;
    } else {
        let release = WrittenPath {
            saving: saving.clone().unbind(),
            mid: mid.clone().unbind(),
        };
        task.call_method1("add_done_callback", (Py::new(task.py(), release)?,))?;
    }
    Ok(())
}

#[pyfunction]
fn media_write_record<'py>(
    uid: i64,
    data: &V<'py>,
    fields: Triple<'py>,
    plan: &V<'py>,
    directory: &V<'py>,
    actions: Quad<'py>,
    written: &V<'py>,
) -> PyResult<V<'py>> {
    let py = directory.py();
    let (mime, name, thumb) = fields;
    let (allocate, thumbnail, replace, failure) = actions;
    let (mid, rel): Pair = if plan.is_truthy()? {
        plan.extract()?
    } else {
        allocate.call1((uid, &mime))?.extract()?
    };
    let full = directory.call_method1("joinpath", (&rel,))?;
    let small = if thumb.is_truthy()? {
        thumbnail.call1((data,))?
    } else {
        py.None().into_bound(py)
    };
    let parts = media_parts(&full, mid.extract()?, data, &small)?;
    if let Err(e) = media_save_parts(&full.getattr("parent")?, &parts, &replace) {
        if e.is_instance_of::<PyOSError>(py) {
            return Err(PyErr::from_value(failure.call1((uid, e.value(py)))?));
        }
        return Err(e);
    }
    written.call1((mid, uid, rel, mime, data.len()?, !small.is_none(), name))
}

#[pyfunction]
pub(super) fn media_drop_stream(out: &V<'_>, paths: &V<'_>) -> PyResult<()> {
    if !out.is_none() {
        if let Err(e) = out.call_method0("close") {
            if !e.is_instance_of::<PyOSError>(out.py()) {
                return Err(e);
            }
        }
    }
    media_discard(paths)
}

#[pyfunction]
fn media_remove_record_files(directory: &V<'_>, mid: &str, rel: &V<'_>) -> PyResult<()> {
    let (file, thumb, tmp, small) = media_cleanup_paths(directory, mid, rel)?;
    let flags = obj!(directory.py(),"missing_ok"=>true);
    for path in [file, thumb, tmp, small] {
        path.call_method("unlink", (), Some(&flags))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_archive_access(
    uid: i64,
    rows: &V<'_>,
    require: &V<'_>,
    error: &V<'_>,
    gone: &V<'_>,
) -> PyResult<()> {
    if !rows.is_truthy()? {
        return Err(PyErr::from_value(error.call1((404, gone))?));
    }
    let py = rows.py();
    let mut args = vec![
        uid.into_pyobject(py)?.into_any(),
        false.into_pyobject(py)?.to_owned().into_any(),
    ];
    for row in rows.try_iter()? {
        args.push(row?.get_item("id")?);
    }
    require.call1(PyTuple::new(py, args)?)?;
    Ok(())
}

#[pyfunction]
pub(super) fn media_archive_live(
    digest: &V<'_>,
    uid: i64,
    path: &V<'_>,
    assets: &V<'_>,
    held: &V<'_>,
    checks: Pair<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    let (live, protected) = checks;
    let ids = if path.is_none() {
        held.clone()
    } else {
        assets.get_item(path)?
    };
    if !live.call1((digest, uid))?.is_truthy()? || protected.call1((uid, ids))?.is_truthy()? {
        return Err(PyErr::from_value(
            error.call1(("доступ к файлу архива изменился",))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_seek_archive<'py>(
    file: &V<'py>,
    chunk: isize,
    sha: bool,
) -> PyResult<(V<'py>, u32, u64, Option<String>)> {
    let (crc, size, digest) = stream_zip_sums(file, chunk, sha)?;
    file.call_method1("seek", (0,))?;
    Ok((file.clone(), crc, size, digest))
}

#[pyfunction]
pub(super) fn media_file_response<'py>(
    row: &V<'py>,
    filename: Option<&str>,
    attachment: bool,
    download: bool,
    cache: &str,
    name: &str,
) -> PyResult<(String, D<'py>)> {
    let mime = media_delivery_mime(row, name, attachment)?;
    Ok((mime, media_headers(row, filename, download, cache)?))
}

#[pyfunction]
fn library_file_path<'py>(
    root: &V<'py>,
    uid: i64,
    ident: &V<'py>,
    directory: &V<'py>,
    storage: &V<'py>,
) -> PyResult<V<'py>> {
    let local = directory
        .call1((root, uid))?
        .call_method1("joinpath", (ident,))?;
    if local.call_method0("is_file")?.is_truthy()? {
        return Ok(local);
    }
    directory
        .call1((storage.call1((root,))?, uid))?
        .call_method1("joinpath", (ident,))
}

#[pyfunction]
fn library_file_asset<'py>(
    root: &V<'py>,
    uid: i64,
    ident: &V<'py>,
    read: &V<'py>,
    file_path: &V<'py>,
) -> PyResult<Pair<'py>> {
    let item = library_item(read.call1((root, uid))?.cast()?, ident, false)?;
    let target = file_path.call1((root, uid, ident))?;
    if !target.call_method0("is_file")?.is_truthy()? {
        return Err(PyKeyError::new_err(ident.clone().unbind()));
    }
    let file = root
        .py()
        .import("pathlib")?
        .call_method1("PurePosixPath", (item.get_item("path")?,))?;
    Ok((target, file.getattr("name")?))
}

#[pyfunction]
pub(super) fn library_prepare_publication<'py>(
    path: &V<'py>,
    job: &D<'py>,
    snapshots: &V<'py>,
    spool: &V<'py>,
    directory: &V<'py>,
) -> PyResult<Publication<'py>> {
    let py = path.py();
    let uid = job.as_any().get_item("owner")?;
    let legacy = !snapshots.is_none();
    let changes = if legacy {
        let file = path.call_method1("joinpath", ("changes.json",))?;
        spool.call_method1("read", (file, PyList::empty(py)))?
    } else {
        PyList::empty(py).into_any()
    };
    let (destination, history) = library_destination(job, legacy)?;
    let created = job.as_any().get_item("created")?;
    let output = spool
        .call_method1("work", (path,))?
        .call_method1("joinpath", ("output",))?;
    let root = spool.call_method1("storage", (path.getattr("parent")?,))?;
    let folder = directory.call1((root, &uid))?;
    folder.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"mode"=>0o700,"parents"=>true,"exist_ok"=>true)),
    )?;
    Ok((
        uid,
        legacy,
        changes,
        destination,
        history,
        created,
        output,
        folder,
    ))
}

#[pyfunction]
pub(super) fn library_finish_publication(
    snapshots: &V<'_>,
    history: &V<'_>,
    names: &V<'_>,
    ids: &V<'_>,
    output: &V<'_>,
    remove: &V<'_>,
) -> PyResult<bool> {
    let py = snapshots.py();
    if !snapshots.is_none() {
        let records = PyDict::new(py);
        for (name, id) in names.try_iter()?.zip(ids.try_iter()?) {
            records.set_item(name?, id?)?;
        }
        snapshots.set_item(history, records)?;
    }
    remove.call((output,), Some(&obj!(py,"ignore_errors"=>true)))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn library_change_entries<'py>(
    entries: &D<'py>,
    action: &str,
    ids: &V<'py>,
    parent: &V<'py>,
    name: &str,
    actions: Triple<'py>,
) -> PyResult<Option<V<'py>>> {
    let (now, create, conflict) = actions;
    match library_edit(entries, action, ids, parent, name, &now, &create) {
        Err(e)
            if e.is_instance_of::<PyValueError>(entries.py())
                && matches!(action, "mkdir" | "move" | "delete") =>
        {
            Err(PyErr::from_value(conflict.call0()?))
        }
        other => other,
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_commit_record, m)?)?;
    m.add_function(wrap_pyfunction!(media_begin_write, m)?)?;
    m.add_function(wrap_pyfunction!(media_track_writer, m)?)?;
    m.add_function(wrap_pyfunction!(media_release_writer, m)?)?;
    m.add_function(wrap_pyfunction!(media_write_record, m)?)?;
    m.add_function(wrap_pyfunction!(media_drop_stream, m)?)?;
    m.add_function(wrap_pyfunction!(media_remove_record_files, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_access, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_live, m)?)?;
    m.add_function(wrap_pyfunction!(media_seek_archive, m)?)?;
    m.add_function(wrap_pyfunction!(media_file_response, m)?)?;
    m.add_function(wrap_pyfunction!(library_file_path, m)?)?;
    m.add_function(wrap_pyfunction!(library_file_asset, m)?)?;
    m.add_function(wrap_pyfunction!(library_prepare_publication, m)?)?;
    m.add_function(wrap_pyfunction!(library_finish_publication, m)?)?;
    m.add_function(wrap_pyfunction!(library_change_entries, m)?)?;
    Ok(())
}
