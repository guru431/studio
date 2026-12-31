//! Постановка и обработка задания в изолированном медиаворкере.
use crate::{
    audio_pipeline::audio_copy,
    media_completion::finish_media,
    media_control::worker_environment,
    media_runner::{worker_begin, worker_needs, worker_secrets},
    worker_control::worker_track,
    worker_recovery::worker_expired,
    worker_schedule::{WorkerSchedule, worker_retry},
};
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::fs::File;
use std::io::{self, Read, Write};
use std::path::PathBuf;
type V<'py> = Bound<'py, PyAny>;
type D<'py> = Bound<'py, PyDict>;

// Проверяем фактически прочитанные байты, даже если исходник вырос после stat.
// Чтение последнего блока размером остаток + 1 отличает конец файла от переполнения.
fn bounded_copy(src: PathBuf, dst: PathBuf, mut remaining: u64) -> io::Result<Option<u64>> {
    let mut input = File::open(src)?;
    let mut output = File::create(dst)?;
    let mut buffer = vec![0; 1 << 20];
    loop {
        let n = remaining.saturating_add(1).min(buffer.len() as u64) as usize;
        let size = input.read(&mut buffer[..n])?;
        if size == 0 {
            return Ok(Some(remaining));
        }
        let Some(left) = remaining.checked_sub(size as u64) else {
            return Ok(None);
        };
        output.write_all(&buffer[..size])?;
        remaining = left;
    }
}

#[pyfunction]
pub(super) fn audio_source_copy(
    py: Python<'_>,
    src: PathBuf,
    dst: PathBuf,
    remaining: u64,
) -> PyResult<Option<u64>> {
    Ok(py.detach(|| bounded_copy(src, dst, remaining))?)
}

#[pyfunction]
pub(super) fn audio_worker_result(
    path: &V<'_>,
    destination: &V<'_>,
    opener: &V<'_>,
    maximum: u64,
    error: &V<'_>,
) -> PyResult<()> {
    // Выход сторонней утилиты читаем только через проверенный дескриптор.
    let source = opener.call1((path,))?;
    let copy = || -> PyResult<()> {
        let read = source.getattr("read")?;
        let target = destination.call_method1("open", ("wb",))?;
        let result = target
            .getattr("write")
            .and_then(|write| audio_copy(&read, &write, maximum));
        target.call_method0("close")?;
        if result?.is_none() {
            return Err(PyErr::from_value(error.call0()?));
        }
        Ok(())
    };
    let result = copy();
    source.call_method0("close")?;
    result
}

fn child<'py>(path: &V<'py>, name: &str) -> PyResult<V<'py>> {
    path.call_method1("joinpath", (name,))
}

fn remove(folder: &V<'_>, rmtree: &V<'_>) -> PyResult<()> {
    rmtree.call((folder,), Some(&obj!(folder.py(),"ignore_errors"=>true)))?;
    Ok(())
}

#[pyfunction]
fn spool_workspace<'py>(path: &V<'py>, storage: &V<'py>) -> PyResult<V<'py>> {
    if !child(path, "external")?
        .call_method0("is_file")?
        .is_truthy()?
    {
        return Ok(path.clone());
    }
    storage
        .call1((path.getattr("parent")?,))?
        .call_method1("joinpath", ("jobs", path.getattr("name")?))
}

#[pyfunction]
fn spool_prepare(path: &V<'_>, storage: &V<'_>, work: &V<'_>) -> PyResult<()> {
    let parent = path.getattr("parent")?;
    if !storage.call1((&parent,))?.eq(&parent)? {
        child(path, "external")?.call_method0("touch")?;
    }
    let directory = child(&work.call1((path,))?, "inputs")?;
    directory.call_method(
        "mkdir",
        (),
        Some(&obj!(path.py(),"mode"=>0o700,"parents"=>true)),
    )?;
    Ok(())
}

#[pyfunction]
fn spool_remove_job(path: &V<'_>, work: &V<'_>, rmtree: &V<'_>) -> PyResult<()> {
    let data = work.call1((path,))?;
    if !data.eq(path)? && data.call_method0("exists")?.is_truthy()? {
        rmtree.call1((data,))?;
    }
    rmtree.call1((path,))?;
    Ok(())
}

#[pyfunction]
fn worker_new_state(
    job: &V<'_>,
    path: &V<'_>,
    spool: &V<'_>,
    tracker: &V<'_>,
    now: &V<'_>,
) -> PyResult<()> {
    let py = path.py();
    job.setattr("path", path)?;
    job.setattr("data", spool.call_method1("work", (path,))?)?;
    let status = obj!(py,"state"=>"running","progress"=>0);
    job.setattr("status", &status)?;
    job.setattr("tracker", tracker.call1((child(path, "run")?, status))?)?;
    job.setattr("available", spool.getattr("LIBRARY_MAX")?)?;
    job.setattr("start", now.call0()?)?;
    job.setattr("last_save", 0)?;
    job.setattr("secrets", PyList::empty(py))?;
    job.setattr("log_bytes", 0)?;
    job.setattr("youtube_login", false)?;
    job.setattr("download_error", "")
}

#[pyfunction]
pub(super) fn worker_open_job<'py>(
    directory: &V<'py>,
    job: &V<'py>,
) -> PyResult<(String, bool, bool, V<'py>)> {
    let (kind, services, broker) = worker_needs(job)?;
    let mode = obj!(directory.py(),"mode"=>0o700);
    child(directory, "output")?.call_method("mkdir", (), Some(&mode))?;
    let home = child(directory, "home")?;
    home.call_method("mkdir", (), Some(&mode))?;
    Ok((kind, services, broker, home))
}

#[pyfunction]
pub(super) fn worker_path_env<'py>(
    job: &V<'py>,
    base: &D<'py>,
    home: &V<'py>,
    proxy: &str,
    storage: &V<'py>,
) -> PyResult<D<'py>> {
    let path = job.getattr("path")?;
    let external = if job.getattr("data")?.eq(&path)? {
        String::new()
    } else {
        storage
            .call1((path.getattr("parent")?,))?
            .str()?
            .extract()?
    };
    worker_environment(
        base,
        home.str()?.extract()?,
        child(home, "deno")?.str()?.extract()?,
        proxy,
        &external,
    )
}

#[pyfunction]
pub(super) fn worker_quota(job: &V<'_>, entries: &V<'_>, library: &V<'_>) -> PyResult<()> {
    let available = library
        .call_method1("usage", (entries,))?
        .get_item("free")?;
    job.setattr("available", &available)?;
    if !available.is_truthy()? {
        job.getattr("status")?.set_item("reason", "quota")?;
        return Err(PyErr::from_value(library.call_method0("Full")?));
    }
    Ok(())
}

#[pyfunction]
fn worker_step(
    job: &V<'_>,
    reader: &V<'_>,
    index: usize,
    count: usize,
    now: &V<'_>,
    mut schedule: PyRefMut<'_, WorkerSchedule>,
) -> PyResult<(&'static str, bool)> {
    poll_worker(job, reader, index, count, now, &mut schedule)
}

pub(super) fn poll_worker(
    job: &V<'_>,
    reader: &V<'_>,
    index: usize,
    count: usize,
    now: &V<'_>,
    schedule: &mut WorkerSchedule,
) -> PyResult<(&'static str, bool)> {
    if reader.call_method0("done")?.is_truthy()? {
        reader.call_method0("result")?;
    }
    job.getattr("tracker")?
        .call_method1("merging", (index, count))?;
    if now.call0()?.extract::<f64>()? - job.getattr("last_save")?.extract::<f64>()? >= 0.5 {
        job.call_method0("save")?;
        job.setattr("last_save", now.call0()?)?;
    }
    let at = now.call0()?.extract()?;
    let cancelled = child(&job.getattr("path")?, "cancel")?
        .call_method0("exists")?
        .is_truthy()?;
    Ok(schedule.poll(at, cancelled))
}

#[pyfunction]
pub(super) fn worker_edit_commands<'py>(
    job: &V<'py>,
    options: &V<'py>,
    services: &D<'py>,
    edit: &V<'py>,
    first: &V<'py>,
) -> PyResult<V<'py>> {
    job.setattr("secrets", worker_secrets(services)?)?;
    let commands = edit.call1((job.getattr("path")?, options, services))?;
    worker_track(&job.getattr("tracker")?, options, first)?;
    Ok(commands)
}

#[pyfunction]
pub(super) fn worker_command_env<'py>(
    job: &V<'py>,
    data: &V<'py>,
    kind: &str,
    env: &D<'py>,
    extra: &D<'py>,
    archives: &D<'py>,
    index: usize,
) -> PyResult<Option<D<'py>>> {
    job.getattr("status")?.set_item("item", index)?;
    if child(&job.getattr("path")?, "cancel")?
        .call_method0("exists")?
        .is_truthy()?
    {
        return Ok(None);
    }
    let command = worker_begin(job, env, extra, archives, index)?;
    if kind == "download"
        && data
            .get_item("download")?
            .call_method1("get", ("fallback_routes",))?
            .is_truthy()?
    {
        job.call_method0("save")?;
    }
    Ok(Some(command))
}

#[pyfunction]
pub(super) fn worker_repeat_command<'py>(
    job: &V<'py>,
    action: &str,
    env: &D<'py>,
    extra: &D<'py>,
    binary: &V<'py>,
    updated: &V<'py>,
) -> PyResult<(bool, V<'py>)> {
    let cookies = child(&child(&job.getattr("path")?, "run")?, "cookies.txt")?;
    let result = worker_retry(
        job,
        action,
        env,
        extra,
        binary,
        updated,
        cookies.str()?.as_any(),
    )?;
    if result.0 && !matches!(action, "refresh" | "cookies") {
        job.call_method0("save")?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn worker_finish_job(
    job: &V<'_>,
    files: &Bound<'_, PyList>,
    failed: bool,
    reason: &str,
    spool: &V<'_>,
    rmtree: &V<'_>,
    now: &V<'_>,
) -> PyResult<()> {
    if files.is_empty() {
        remove(&child(&job.getattr("data")?, "output")?, rmtree)?;
    }
    spool.call_method1(
        "write",
        (child(&job.getattr("path")?, "files.json")?, files),
    )?;
    let status = job.getattr("status")?;
    let rows = job.getattr("tracker")?.getattr("rows")?;
    finish_media(
        status.cast()?,
        rows.cast()?,
        files,
        failed,
        reason,
        now.call0()?.extract()?,
    )?;
    job.call_method0("save")?;
    Ok(())
}

#[pyfunction]
pub(super) fn worker_expire_audio(
    directory: &V<'_>,
    now: f64,
    lifetime: f64,
    rmtree: &V<'_>,
) -> PyResult<()> {
    let folders = directory.call_method1("glob", ("job-*",))?;
    for folder in worker_expired(&folders, now, lifetime)? {
        remove(&folder, rmtree)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn worker_restore_library(
    path: &V<'_>,
    job: &V<'_>,
    status: &V<'_>,
    snapshots: &V<'_>,
    read: &V<'_>,
    library: &V<'_>,
) -> PyResult<bool> {
    let py = path.py();
    let publish = || -> PyResult<()> {
        let previous = status.call_method1("get", ("files", PyList::empty(py)))?;
        let names = read.call1((child(path, "files.json")?, previous))?;
        library.call_method(
            "publish",
            (path, job, names),
            Some(&obj!(py,"snapshots"=>snapshots)),
        )?;
        Ok(())
    };
    match publish() {
        Ok(()) => Ok(true),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance(py, &library.getattr("Conflict")?) =>
        {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn worker_cancel_staged(path: &V<'_>, work: &V<'_>, rmtree: &V<'_>) -> PyResult<()> {
    child(path, "cookies.txt")?.call_method(
        "unlink",
        (),
        Some(&obj!(path.py(),"missing_ok"=>true)),
    )?;
    remove(&child(&work.call1((path,))?, "inputs")?, rmtree)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_source_copy, m)?)?;
    m.add_function(wrap_pyfunction!(audio_worker_result, m)?)?;
    m.add_function(wrap_pyfunction!(spool_workspace, m)?)?;
    m.add_function(wrap_pyfunction!(spool_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(spool_remove_job, m)?)?;
    m.add_function(wrap_pyfunction!(worker_new_state, m)?)?;
    m.add_function(wrap_pyfunction!(worker_open_job, m)?)?;
    m.add_function(wrap_pyfunction!(worker_path_env, m)?)?;
    m.add_function(wrap_pyfunction!(worker_quota, m)?)?;
    m.add_function(wrap_pyfunction!(worker_step, m)?)?;
    m.add_function(wrap_pyfunction!(worker_edit_commands, m)?)?;
    m.add_function(wrap_pyfunction!(worker_command_env, m)?)?;
    m.add_function(wrap_pyfunction!(worker_repeat_command, m)?)?;
    m.add_function(wrap_pyfunction!(worker_finish_job, m)?)?;
    m.add_function(wrap_pyfunction!(worker_expire_audio, m)?)?;
    m.add_function(wrap_pyfunction!(worker_restore_library, m)?)?;
    m.add_function(wrap_pyfunction!(worker_cancel_staged, m)?)?;
    Ok(())
}
