//! Работа с файлами очереди, источниками редактора и записью индекса медиатеки.
use crate::broker_policy::media_cache_policy;
use crate::library::library_usage;
use crate::library_publication::{
    library_allocate, library_commit_files, library_publication_status, media_stage_records,
};
use crate::media_runner::worker_command;
use crate::worker_pipeline::worker_copy_stream;
use crate::worker_schedule::worker_cleanup_paths;
use pyo3::exceptions::{PyFileExistsError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::fs::File;
use std::io::{Read, Write};
use std::path::PathBuf;
type V<'py> = Bound<'py, PyAny>;
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

fn child<'py>(path: &V<'py>, name: &str) -> PyResult<V<'py>> {
    path.call_method1("joinpath", (name,))
}

#[pyfunction]
fn worker_metadata<'py>(
    cache: &D<'py>,
    path: &V<'py>,
    job: &V<'py>,
    read: &V<'py>,
) -> PyResult<D<'py>> {
    if !job.is_none() {
        return media_cache_policy(cache, path, job);
    }
    if let Some(value) = cache.get_item(path)? {
        return Ok(value.cast_into()?);
    }
    media_cache_policy(
        cache,
        path,
        &read.call1((child(path, "job.json")?, PyDict::new(path.py())))?,
    )
}

#[pyfunction]
fn worker_authorized(token: &V<'_>, spool: &V<'_>, metadata: &V<'_>, db: &V<'_>) -> PyResult<bool> {
    if !spool
        .getattr("IDENT")?
        .call_method1("fullmatch", (token,))?
        .is_truthy()?
    {
        return Ok(false);
    }
    let path = spool
        .call_method0("root")?
        .call_method1("joinpath", (token,))?;
    let job = metadata.call1((&path,))?;
    if child(&path, "cancel")?
        .call_method0("exists")?
        .is_truthy()?
    {
        return Ok(false);
    }
    let owner = job.call_method1("get", ("owner",))?;
    Ok(!db
        .call_method1(
            "execute",
            (
                "SELECT 1 FROM users WHERE id = ? AND disabled = 0",
                (owner,),
            ),
        )?
        .call_method0("fetchone")?
        .is_none())
}

#[pyfunction]
pub(super) fn worker_stage(
    folder: &V<'_>,
    job: &V<'_>,
    phase: &str,
    spool: &V<'_>,
    cookies: &V<'_>,
    fail: &V<'_>,
    cache: &V<'_>,
) -> PyResult<()> {
    let py = folder.py();
    if let Err(e) = folder.call_method("mkdir", (), Some(&obj!(py,"mode"=>0o700))) {
        if e.is_instance_of::<PyFileExistsError>(py) {
            fail.call1((409, "media_state", "Задание уже готовится"))?;
        }
        return Err(e);
    }
    let stage = || -> PyResult<()> {
        if !media_stage_records(folder, job, phase, spool, cookies)? {
            fail.call1((422, "cookies", "Сначала сохраните личные cookies YouTube"))?;
        }
        Ok(())
    };
    if let Err(e) = stage() {
        spool.call_method1("remove_job", (folder,))?;
        if e.is_instance_of::<PyOSError>(py)
            && spool
                .getattr("SPACE_ERRORS")?
                .contains(e.value(py).getattr("errno")?)?
        {
            fail.call1((507, "media_space", "Недостаточно места для обработки медиа"))?;
        }
        return Err(e);
    }
    cache.call1((folder, job))?;
    Ok(())
}

#[pyfunction]
fn worker_save(job: &V<'_>, spool: &V<'_>) -> PyResult<()> {
    let path = job.getattr("path")?;
    let status = job.getattr("status")?;
    let command = || -> PyResult<Option<String>> {
        let file = spool.call_method1(
            "open_regular",
            (child(&child(&path, "run")?, ".ffmpeg-command")?,),
        )?;
        let data = file.call_method1("read", (3000,));
        file.call_method0("close")?;
        Ok(worker_command(
            data?.extract()?,
            vec![
                path.str()?.extract()?,
                job.getattr("data")?.str()?.extract()?,
            ],
        ))
    };
    match command() {
        Ok(Some(value)) => status.set_item("command", value)?,
        Err(e) if !e.is_instance_of::<PyOSError>(job.py()) => return Err(e),
        _ => (),
    }
    spool.call_method1("write", (child(&path, "status.json")?, status))?;
    Ok(())
}

#[pyfunction]
fn worker_clean_files(path: &V<'_>, data: &V<'_>, restart: bool, rmtree: &V<'_>) -> PyResult<()> {
    let py = path.py();
    let (files, directories) = worker_cleanup_paths(path, data, restart)?;
    let flags = obj!(py,"missing_ok"=>true);
    for file in files {
        file.call_method("unlink", (), Some(&flags))?;
    }
    let flags = obj!(py,"ignore_errors"=>true);
    for dir in directories {
        rmtree.call((dir,), Some(&flags))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn worker_resume_file(
    file: &V<'_>,
    target: &V<'_>,
    remaining: u64,
    root: &V<'_>,
    control: &V<'_>,
    spool: &V<'_>,
    usage: &V<'_>,
) -> PyResult<u64> {
    let py = file.py();
    let src = spool.call_method1("open_regular", (file,))?;
    let copy = || -> PyResult<u64> {
        let size = py
            .import("os")?
            .call_method1("fstat", (src.call_method0("fileno")?,))?
            .getattr("st_size")?
            .extract::<u64>()?;
        if size > remaining
            || usage.call1((root,))?.getattr("free")?.extract::<u64>()?
                < size.saturating_add(spool.getattr("DISK_FLOOR")?.extract()?)
        {
            return Ok(0);
        }
        target.getattr("parent")?.call_method(
            "mkdir",
            (),
            Some(&obj!(py,"mode"=>0o700,"parents"=>true,"exist_ok"=>true)),
        )?;
        let out = target.call_method1("open", ("xb",))?;
        let result = (|| {
            worker_copy_stream(
                &src.getattr("read")?,
                &out.getattr("write")?,
                &child(control, "purge")?.getattr("exists")?,
                &py.None().into_bound(py),
                0,
            )
        })();
        out.call_method0("close")?;
        if !result?.is_empty() {
            return Err(PyOSError::new_err(()));
        }
        Ok(size)
    };
    let result = copy();
    src.call_method0("close")?;
    result
}

// Источник и назначение уже проверены worker_copy_sources. Чтение и запись
// идут без GIL. Резерв свободного места проверяем заново перед каждым блоком.
#[pyfunction]
pub(super) fn worker_input_file(
    source: PathBuf,
    target: &V<'_>,
    cancel: PathBuf,
    usage: &V<'_>,
    reserve: u64,
) -> PyResult<&'static str> {
    let py = target.py();
    let folder = target.getattr("parent")?;
    folder.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"parents"=>true,"exist_ok"=>true)),
    )?;
    let path = target.extract::<PathBuf>()?;
    let (mut src, mut dst) =
        py.detach(|| -> std::io::Result<_> { Ok((File::open(source)?, File::create_new(path)?)) })?;
    let mut buffer = vec![0; 4 << 20];
    loop {
        let size = py.detach(|| src.read(&mut buffer))?;
        if size == 0 {
            return Ok("");
        }
        if py.detach(|| cancel.exists()) {
            return Ok("cancelled");
        }
        if usage.call1((&folder,))?.getattr("free")?.extract::<u64>()?
            < reserve.saturating_add(size as u64)
        {
            return Ok("space");
        }
        py.detach(|| dst.write_all(&buffer[..size]))?;
    }
}

#[pyfunction]
pub(super) fn library_link(
    source: &V<'_>,
    target: &V<'_>,
    folder: &V<'_>,
    reserve: u64,
    io: Triple<'_>,
    fallback: &V<'_>,
    no_space: i32,
) -> PyResult<()> {
    let (link, usage, copy) = io;
    if let Err(e) = link.call1((source, target)) {
        let py = source.py();
        if !e.is_instance_of::<PyOSError>(py)
            || !fallback.contains(e.value(py).getattr("errno")?)?
        {
            return Err(e);
        }
        let free = usage.call1((folder,))?.getattr("free")?.extract::<u64>()?;
        let size = source
            .call_method0("stat")?
            .getattr("st_size")?
            .extract::<u64>()?;
        if free < size.saturating_add(reserve) {
            return Err(PyOSError::new_err((no_space, "media storage full")));
        }
        copy.call1((source, target))?;
    }
    Ok(())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn library_publish_batch<'py>(
    paths: Triple<'py>,
    entries: &D<'py>,
    names: &L<'py>,
    prepared: &D<'py>,
    destination: &str,
    history: (L<'py>, V<'py>, V<'py>),
    created: &V<'py>,
    downloads: &V<'py>,
    io: Triple<'py>,
    adapters: Triple<'py>,
    limit: u64,
) -> PyResult<(Option<bool>, Option<L<'py>>)> {
    let py = entries.py();
    let (read, write, replace) = io;
    if let Some(status) = library_publication_status(&paths.0, entries, &read)? {
        return Ok((Some(status), None));
    }
    let (changes, snapshots, key) = history;
    let (previous, free) = if snapshots.is_none() {
        (
            PyDict::new(py),
            Some(
                library_usage(py, entries, limit)?
                    .as_any()
                    .get_item("free")?
                    .extract()?,
            ),
        )
    } else {
        (
            snapshots
                .call_method1("get", (key, PyDict::new(py)))?
                .cast_into()?,
            None,
        )
    };
    let (ids, copies) = library_allocate(
        entries,
        names,
        prepared,
        destination,
        (changes, previous),
        (created.clone(), free),
        adapters,
    )?;
    library_commit_files(
        paths,
        prepared,
        names,
        &ids,
        PyList::new(py, copies)?.as_any(),
        downloads,
        (write, replace),
    )?;
    Ok((None, Some(ids)))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_publish_batch, m)?)?;
    m.add_function(wrap_pyfunction!(worker_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(worker_authorized, m)?)?;
    m.add_function(wrap_pyfunction!(worker_stage, m)?)?;
    m.add_function(wrap_pyfunction!(worker_save, m)?)?;
    m.add_function(wrap_pyfunction!(worker_clean_files, m)?)?;
    m.add_function(wrap_pyfunction!(worker_resume_file, m)?)?;
    m.add_function(wrap_pyfunction!(worker_input_file, m)?)?;
    m.add_function(wrap_pyfunction!(library_link, m)?)?;
    Ok(())
}
