//! Приём входных файлов, переходы очереди и выдача ранее опубликованных результатов.
use crate::{
    disk_resources::TransferBudget,
    media_completion::result_archive,
    media_staging::{media_ready, media_result_paths, media_start_error},
    workbench_jobs::{media_proxy_policy, media_result_file, media_verify_job},
    worker_control::{media_retry_manifest, media_retry_plan},
    worker_recovery::worker_stop_jobs,
};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type V<'py> = Bound<'py, PyAny>;
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

fn child<'py>(path: &V<'py>, name: &str) -> PyResult<V<'py>> {
    path.call_method1("joinpath", (name,))
}

fn reject<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

fn active(path: &V<'_>, error: &V<'_>) -> PyResult<()> {
    if child(path, "cancel")?.call_method0("exists")?.is_truthy()? {
        return reject(error, 409, "media_state", "Задание остановлено");
    }
    Ok(())
}

#[pyfunction]
fn media_job_policy<'py>(
    token: &V<'py>,
    check: &V<'py>,
    spool: &V<'py>,
    metadata: &V<'py>,
    proxy: &V<'py>,
    kind: &V<'py>,
    settings: &V<'py>,
) -> PyResult<V<'py>> {
    if !check.call1((token,))?.is_truthy()? {
        return Err(PyValueError::new_err("inactive owner"));
    }
    let path = spool
        .call_method0("root")?
        .call_method1("joinpath", (token,))?;
    let status = spool.call_method1("status", (&path,))?;
    media_proxy_policy(&path, status.cast()?, metadata, proxy, kind, settings)
}

#[pyfunction]
fn media_check_worker<'py>(spool: &V<'py>, now: &V<'py>, error: &V<'py>) -> PyResult<Pair<'py>> {
    let path = spool.call_method0("root")?;
    let empty = PyDict::new(spool.py());
    let worker = if path.is_truthy()? {
        spool.call_method1("read", (child(&path, "worker.json")?, empty))?
    } else {
        empty.into_any()
    };
    if !media_ready(worker.cast()?, now.call0()?.extract()?)? {
        return reject(
            error,
            503,
            "media_worker",
            "Обработчик медиа на сервере недоступен",
        );
    }
    Ok((path, worker))
}

#[pyfunction]
fn media_owner_job<'py>(
    spool: &V<'py>,
    id: &str,
    uid: &V<'py>,
    metadata: &V<'py>,
    error: &V<'py>,
) -> PyResult<Pair<'py>> {
    match media_verify_job(&spool.call_method0("root")?, id, uid, spool, metadata)? {
        Some(result) => Ok(result),
        None => reject(error, 404, "not_found", "Задание не найдено"),
    }
}

#[pyfunction]
fn media_signal_stop(
    uid: &V<'_>,
    purge: bool,
    spool: &V<'_>,
    broker: &V<'_>,
    clear: &V<'_>,
) -> PyResult<()> {
    let path = spool.call_method0("root")?;
    if path.is_none() {
        return Ok(());
    }
    worker_stop_jobs(
        &spool.call_method1("jobs", (&path,))?,
        uid,
        purge,
        spool,
        broker,
    )?;
    if purge {
        clear.call1((path, uid))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_retry_folder<'py>(
    folder: &V<'py>,
    request: &V<'py>,
    spool: &V<'py>,
    owned: &V<'py>,
    error: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    if !folder.call_method0("exists")?.is_truthy()? {
        return Ok(None);
    }
    if child(folder, "status.json")?
        .call_method0("exists")?
        .is_truthy()?
    {
        let (_, next_job): Pair = owned.call1((request, folder.getattr("name")?))?.extract()?;
        if !spool
            .call_method1("status", (folder,))?
            .call_method1("get", ("state",))?
            .eq("uploading")?
        {
            return Ok(Some(next_job));
        }
    }
    reject(
        error,
        409,
        "media_state",
        "Продолжение загрузки уже готовится",
    )
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn media_retry_stage<'py>(
    path: &V<'py>,
    uid: &V<'py>,
    original: &D<'py>,
    body: &V<'py>,
    worker: &V<'py>,
    entries: &D<'py>,
    server: &V<'py>,
    adapters: Triple<'py>,
    error: &V<'py>,
) -> PyResult<(D<'py>, &'static str)> {
    let (queue, read, now) = adapters;
    let (options, refusal) = media_retry_plan(original, body, worker, server)?;
    if let Some((status, code, message)) = refusal {
        return reject(error, status, code, message);
    }
    queue.call1((path.getattr("parent")?, uid))?;
    let records = read.call1((child(path, "downloaded.json")?, PyList::empty(path.py())))?;
    media_retry_manifest(
        original,
        uid,
        path.getattr("name")?.extract()?,
        &options,
        records.cast()?,
        entries,
        now.call0()?.extract()?,
    )
}

#[pyfunction]
pub(super) fn media_upload_chunk(
    mut budget: PyRefMut<'_, TransferBudget>,
    chunk: &V<'_>,
    path: &V<'_>,
    temp: &V<'_>,
    usage: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if !budget.accept(chunk)? {
        return reject(
            error,
            413,
            "media_size",
            "Превышен предел размера исходных файлов",
        );
    }
    active(path, error)?;
    let free = usage
        .call1((temp.getattr("parent")?,))?
        .getattr("free")?
        .extract()?;
    if !budget.fits(free) {
        return reject(
            error,
            507,
            "media_space",
            "Недостаточно места для обработки медиа",
        );
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_finish_upload(
    path: &V<'_>,
    temp: &V<'_>,
    target: &V<'_>,
    utime: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    let py = path.py();
    active(path, error)?;
    target.getattr("parent")?.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"mode"=>0o700,"parents"=>true,"exist_ok"=>true)),
    )?;
    temp.call_method1("replace", (target,))?;
    utime.call1((child(path, "status.json")?, py.None()))?;
    Ok(())
}

#[pyfunction]
pub(super) fn media_close_upload(
    path: &V<'_>,
    temp: &V<'_>,
    staged: &V<'_>,
    write: &V<'_>,
) -> PyResult<()> {
    let py = path.py();
    temp.call_method("unlink", (), Some(&obj!(py,"missing_ok"=>true)))?;
    staged.call_method1("discard", (path,))?;
    if child(path, "cancel")?.call_method0("exists")?.is_truthy()? {
        write.call1((child(path, "status.json")?, obj!(py,"state"=>"cancelled")))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_start_job(
    path: &V<'_>,
    job: &V<'_>,
    spool: &V<'_>,
    uploading: &V<'_>,
    files: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    let state = spool
        .call_method1("status", (path,))?
        .call_method1("get", ("state",))?;
    if state.eq("queued")? || state.eq("running")? || state.eq("done")? {
        return Ok(());
    }
    uploading.call1((path,))?;
    active(path, error)?;
    let cookies = child(path, "cookies.txt")?.getattr("is_file")?;
    if let Some((status, code, message)) = media_start_error(job, files, &cookies)? {
        return reject(error, status, code, message);
    }
    spool.call_method1(
        "write",
        (
            child(path, "status.json")?,
            obj!(path.py(),"state"=>"queued"),
        ),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn media_selection_paths<'py>(
    names: &L<'py>,
    changes: &L<'py>,
    assets: Option<&L<'py>>,
    indexed: Option<&D<'py>>,
    job: &V<'py>,
    path: &V<'py>,
    adapters: Triple<'py>,
) -> PyResult<L<'py>> {
    let (local, asset, error) = adapters;
    let Some(selected) = result_archive(names, changes, assets, indexed)? else {
        return reject(&error, 404, "empty", "Нет новых файлов");
    };
    if selected.is_empty() {
        return reject(&error, 404, "empty", "Файл не найден");
    }
    media_result_paths(&selected, job, path, &local, &asset, assets.is_some())
}

#[pyfunction]
pub(super) fn media_verify_outputs(entries: &V<'_>) -> PyResult<bool> {
    for item in entries.try_iter()? {
        if !item?.get_item(1)?.call_method0("is_file")?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
fn media_output_path<'py>(
    path: &V<'py>,
    name: &V<'py>,
    spool: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let find = || -> PyResult<V<'py>> {
        let output = child(
            &spool
                .call_method1("work", (path,))?
                .call_method0("resolve")?,
            "output",
        )?;
        let target =
            output.call_method1("joinpath", (spool.call_method1("relative_name", (name,))?,))?;
        spool
            .call_method1("open_regular", (&target,))?
            .call_method0("close")?;
        Ok(target)
    };
    let py = path.py();
    match find() {
        Err(e) if e.is_instance_of::<PyOSError>(py) || e.is_instance_of::<PyValueError>(py) => {
            reject(error, 404, "not_found", "Файл не найден")
        }
        result => result,
    }
}

#[pyfunction]
fn media_result_asset<'py>(
    path: &V<'py>,
    names: &V<'py>,
    index: &V<'py>,
    read: &V<'py>,
    asset: &V<'py>,
    output: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    match media_result_file(path, names, index, read, asset, output)? {
        Some(result) => Ok(result),
        None => reject(error, 404, "not_found", "Файл не найден"),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_job_policy, m)?)?;
    m.add_function(wrap_pyfunction!(media_check_worker, m)?)?;
    m.add_function(wrap_pyfunction!(media_owner_job, m)?)?;
    m.add_function(wrap_pyfunction!(media_signal_stop, m)?)?;
    m.add_function(wrap_pyfunction!(media_retry_folder, m)?)?;
    m.add_function(wrap_pyfunction!(media_retry_stage, m)?)?;
    m.add_function(wrap_pyfunction!(media_upload_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(media_finish_upload, m)?)?;
    m.add_function(wrap_pyfunction!(media_close_upload, m)?)?;
    m.add_function(wrap_pyfunction!(media_start_job, m)?)?;
    m.add_function(wrap_pyfunction!(media_selection_paths, m)?)?;
    m.add_function(wrap_pyfunction!(media_verify_outputs, m)?)?;
    m.add_function(wrap_pyfunction!(media_output_path, m)?)?;
    m.add_function(wrap_pyfunction!(media_result_asset, m)?)?;
    Ok(())
}
