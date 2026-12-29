//! Учет файлов до записи нового индекса и после неё. Вызывается под блокировкой владельца.
use crate::library::library_children;
use crate::media_index::library_publish;
use crate::media_inventory::{
    library_downloaded, library_legacy, library_plan, library_previous, library_unclaimed,
};
use crate::media_records::{library_committed, library_transfers, library_unpublished};
use crate::media_staging::library_prefix;
use crate::worker_recovery::library_measure;
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Triple<'py> = (Value<'py>, Value<'py>, Value<'py>);

fn unlink(path: &Value<'_>) -> PyResult<()> {
    path.call_method("unlink", (), Some(&obj!(path.py(),"missing_ok"=>true)))?;
    Ok(())
}

#[pyfunction]
pub(super) fn library_start_write<'py>(
    entries: &Dict<'py>,
    intent: &Value<'py>,
    read: &Value<'py>,
    remove: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let previous = library_previous(entries)?;
    let names = read.call1((intent, PyList::empty(entries.py())))?;
    for key in library_unclaimed(entries, &names)? {
        remove.call1((key,))?;
    }
    unlink(intent)?;
    Ok(previous)
}

#[pyfunction]
pub(super) fn library_after_write(
    entries: &Dict<'_>,
    previous: &Value<'_>,
    intent: &Value<'_>,
    remove: &Value<'_>,
    failed: bool,
) -> PyResult<()> {
    if failed {
        for key in library_unpublished(entries, previous)? {
            remove.call1((key,))?;
        }
    } else {
        if let Err(e) = unlink(intent) {
            if !e.is_instance_of::<PyOSError>(intent.py()) {
                return Err(e);
            }
        }
        let removed = previous.sub(entries.call_method0("keys")?)?;
        for key in removed.try_iter()? {
            remove.call1((key?,))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn library_folder<'py>(
    entries: &Dict<'py>,
    parent: &Value<'py>,
    legacy_dir: &Value<'py>,
    maximum: u64,
) -> PyResult<Dict<'py>> {
    let prefix = library_prefix(entries, parent)?;
    if legacy_dir.is_truthy()? {
        for item in library_legacy(entries, &prefix)? {
            let (key, row): (Value, Value) = item.extract()?;
            let path = legacy_dir.call_method1("joinpath", (key,))?;
            match path.call_method0("stat") {
                Ok(info) => row.set_item("modified", info.getattr("st_mtime")?)?,
                Err(e) if e.is_instance_of::<PyOSError>(entries.py()) => (),
                Err(e) => return Err(e),
            }
        }
    }
    library_children(entries.py(), entries, &prefix, maximum)
}

#[pyfunction]
pub(super) fn library_publication_status(
    path: &Value<'_>,
    entries: &Dict<'_>,
    read: &Value<'_>,
) -> PyResult<Option<bool>> {
    if path
        .call_method1("joinpath", ("purge",))?
        .call_method0("exists")?
        .is_truthy()?
    {
        return Ok(Some(false));
    }
    let assets = path.call_method1("joinpath", ("assets.json",))?;
    let existing = read.call1((assets, PyList::empty(path.py())))?;
    Ok(library_committed(&existing, entries)?.then_some(true))
}

#[pyfunction]
pub(super) fn library_allocate<'py>(
    entries: &Dict<'py>,
    names: &List<'py>,
    prepared: &Dict<'py>,
    destination: &str,
    history: (List<'py>, Dict<'py>),
    quota: (Value<'py>, Option<u64>),
    adapters: Triple<'py>,
) -> PyResult<(List<'py>, Vec<usize>)> {
    let py = entries.py();
    let (changes, previous) = history;
    let (created, free) = quota;
    let (create, full, conflict) = adapters;
    let files = library_plan(
        names,
        &library_measure(prepared)?,
        destination,
        &changes,
        &previous,
    )?;
    match library_publish(entries, &files, &created, free, &create) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let error = if e.value(py).str()?.eq("quota") {
                full
            } else {
                conflict
            };
            Err(PyErr::from_value(error.call0()?))
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn library_commit_files(
    paths: Triple<'_>,
    prepared: &Dict<'_>,
    names: &List<'_>,
    ids: &List<'_>,
    copies: &Value<'_>,
    downloads: &Value<'_>,
    adapters: (Value<'_>, Value<'_>),
) -> PyResult<()> {
    let (path, folder, intent) = paths;
    let (write, replace) = adapters;
    let (links, targets) = library_transfers(prepared, &folder, ids, copies)?;
    // Продолжение загрузки пропускает только файлы, найденные в зафиксированном индексе.
    if downloads.is_truthy()? {
        let downloaded = library_downloaded(names, ids, downloads.cast()?)?;
        write.call1((
            path.call_method1("joinpath", ("downloaded.json",))?,
            downloaded,
        ))?;
    }
    write.call1((path.call_method1("joinpath", ("assets.json",))?, ids))?;
    // План обязателен до первого переименования, иначе не удастся восстановиться после сбоя.
    write.call1((intent, targets))?;
    for pair in links {
        replace.call1((pair.get_item(0)?, pair.get_item(1)?))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn library_clear(entries: &Dict<'_>, folders: &Value<'_>) -> PyResult<()> {
    for base in folders.try_iter()? {
        let base = base?;
        if base.call_method0("is_dir")?.is_truthy()? {
            let names = PyList::empty(entries.py());
            for item in base.call_method0("iterdir")?.try_iter()? {
                names.append(item?.getattr("name")?)?;
            }
            for key in library_unclaimed(entries, &names)? {
                unlink(&base.call_method1("joinpath", (key,))?)?;
            }
        }
    }
    entries.clear();
    Ok(())
}

#[pyfunction]
pub(super) fn media_stage_records(
    folder: &Value<'_>,
    job: &Value<'_>,
    phase: &str,
    spool: &Value<'_>,
    cookies: &Value<'_>,
) -> PyResult<bool> {
    let py = folder.py();
    spool.call_method1("prepare", (folder,))?;
    let download = job.call_method1("get", ("download",))?;
    if download.is_truthy()?
        && download
            .call_method1("get", ("saved_cookies",))?
            .is_truthy()?
    {
        let saved = cookies.call1((job.get_item("owner")?,))?;
        if !saved.is_truthy()? {
            return Ok(false);
        }
        let options = obj!(py,"encoding"=>"utf-8","newline"=>"\n");
        folder
            .call_method1("joinpath", ("cookies.txt",))?
            .call_method("write_text", (saved,), Some(&options))?;
    }
    spool.call_method1(
        "write",
        (folder.call_method1("joinpath", ("job.json",))?, job),
    )?;
    spool.call_method1(
        "write",
        (
            folder.call_method1("joinpath", ("status.json",))?,
            obj!(py,"state"=>phase),
        ),
    )?;
    Ok(true)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_start_write, m)?)?;
    m.add_function(wrap_pyfunction!(library_after_write, m)?)?;
    m.add_function(wrap_pyfunction!(library_folder, m)?)?;
    m.add_function(wrap_pyfunction!(library_publication_status, m)?)?;
    m.add_function(wrap_pyfunction!(library_allocate, m)?)?;
    m.add_function(wrap_pyfunction!(library_commit_files, m)?)?;
    m.add_function(wrap_pyfunction!(library_clear, m)?)?;
    m.add_function(wrap_pyfunction!(media_stage_records, m)?)?;
    Ok(())
}
