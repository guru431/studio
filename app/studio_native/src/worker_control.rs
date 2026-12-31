//! Допуск и повтор заданий, контроль объёма результатов и временных файлов.
use crate::media_control::{resume_job, resume_options, worker_limit};
use crate::media_index::completed_downloads;
use crate::media_runner::media_proxy_mode;
use crate::media_workbench::{media_confirm, media_resume_error};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Refusal = (u16, &'static str, &'static str);

#[pyfunction]
fn worker_budget(
    job: &Value<'_>,
    output: (u64, u64),
    working: (u64, u64),
    limits: (u64, u64, u64),
    archive: &Value<'_>,
    free: &Value<'_>,
) -> PyResult<&'static str> {
    let policy = (
        job.getattr("tracker")?.getattr("track")?,
        job.getattr("available")?.extract()?,
    );
    let (reason, available) = evaluate_budget(policy, output, working, limits, archive, || {
        free.call0()?.extract()
    })?;
    if let Some(size) = available {
        job.getattr("status")?.set_item("disk_free", size)?;
    }
    Ok(reason)
}

pub(super) fn evaluate_budget(
    policy: (Value<'_>, u64),
    output: (u64, u64),
    working: (u64, u64),
    limits: (u64, u64, u64),
    archive: &Value<'_>,
    free: impl FnOnce() -> PyResult<u64>,
) -> PyResult<(&'static str, Option<u64>)> {
    let (mut maximum, reserve, floor) = limits;
    let (track, quota) = policy;
    if track.is_truthy()? && track.call_method1("get", ("operation",))?.eq("unpack")? {
        maximum = archive
            .call0()?
            .get_item(0)?
            .extract::<u64>()?
            .saturating_add(1);
    }
    let reason = worker_limit(
        output.0, output.1, working.0, working.1, maximum, reserve, quota,
    );
    if reason.is_empty() {
        let available = free()?;
        if available < floor {
            return Ok(("space", Some(available)));
        }
    }
    Ok((reason, None))
}

#[pyfunction]
pub(super) fn worker_failure(
    status: &Dict<'_>,
    error: &Value<'_>,
    space_errors: &Value<'_>,
    now: &Value<'_>,
) -> PyResult<()> {
    let space =
        error.is_instance_of::<PyOSError>() && space_errors.contains(error.getattr("errno")?)?;
    status.set_item("state", "failed")?;
    status.set_item("finished", now)?;
    status.set_item("reason", if space { "space" } else { "worker" })
}

#[pyfunction]
pub(super) fn worker_waiting<'py>(
    folders: &Value<'py>,
    status: &Value<'py>,
    cancelled: &Value<'py>,
) -> PyResult<List<'py>> {
    let queued = PyList::empty(folders.py());
    for path in folders.try_iter()? {
        let path = path?;
        if status
            .call1((&path,))?
            .call_method1("get", ("state",))?
            .eq("queued")?
        {
            let skip = if cancelled.is_none() {
                path.call_method1("joinpath", ("cancel",))?
                    .call_method0("exists")?
                    .is_truthy()?
            } else {
                cancelled.call1((&path,))?.is_truthy()?
            };
            if !skip {
                queued.append(path)?;
            }
        }
    }
    Ok(queued)
}

#[pyfunction]
pub(super) fn worker_track(
    tracker: &Value<'_>,
    options: &Value<'_>,
    first: &Value<'_>,
) -> PyResult<()> {
    if options.is_truthy()? {
        let mode = options.call_method1("get", ("operation",))?;
        if mode.is_truthy()? {
            tracker.call_method1("begin", (first.call0()?,))?;
            if !mode.eq("probe")? {
                tracker.setattr("track", options)?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_idle_uploads(
    folders: &Value<'_>,
    staged: &Value<'_>,
    status: &Value<'_>,
    age: &Value<'_>,
    timeout: f64,
    cancel: &Value<'_>,
) -> PyResult<()> {
    expire_staged(folders, staged, status, |folder, file| {
        if age.call1((file,))?.gt(timeout)? {
            cancel.call1((folder, file))?;
        }
        Ok(())
    })
}

pub(super) fn expire_staged(
    folders: &Value<'_>,
    staged: &Value<'_>,
    status: &Value<'_>,
    check: impl Fn(&Value<'_>, &Value<'_>) -> PyResult<()>,
) -> PyResult<()> {
    for folder in folders.try_iter()? {
        let folder = folder?;
        if staged.contains(&folder)?
            || !status
                .call1((&folder,))?
                .call_method1("get", ("state",))?
                .eq("uploading")?
        {
            continue;
        }
        let file = folder.call_method1("joinpath", ("status.json",))?;
        if let Err(error) = check(&folder, &file) {
            if !error.is_instance_of::<PyFileNotFoundError>(folder.py()) {
                return Err(error);
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_stage_job<'py>(
    job: &Dict<'py>,
    uid: &Value<'py>,
    now: &Value<'py>,
    confirmed: bool,
    environment: &Value<'py>,
    personal: &Value<'py>,
    server: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    job.set_item("owner", uid)?;
    job.set_item("created", now)?;
    let download = job.as_any().get_item("download")?;
    if !download.is_truthy()? {
        return Ok(None);
    }
    if let Some(error) = media_confirm(&download, confirmed, environment)? {
        return Err(PyValueError::new_err(error));
    }
    match media_proxy_mode(download.cast()?, uid, personal, server) {
        Ok(url) => Ok(Some(url)),
        Err(error) if error.is_instance_of::<PyValueError>(job.py()) => Err(PyValueError::new_err(
            (409, "media_proxy", "Прокси не настроен на сервере"),
        )),
        Err(error) => Err(error),
    }
}

#[pyfunction]
pub(super) fn media_retry_plan<'py>(
    original: &Value<'py>,
    body: &Value<'py>,
    worker: &Value<'py>,
    server: &Value<'py>,
) -> PyResult<(Dict<'py>, Option<Refusal>)> {
    let options = resume_options(
        original,
        body.getattr("cookies")?.is_truthy()?,
        body.getattr("direct")?.is_truthy()?,
    )?;
    let error = media_resume_error(&options, worker, server)?;
    Ok((options, error))
}

#[pyfunction]
pub(super) fn media_retry_manifest<'py>(
    original: &Dict<'py>,
    uid: &Value<'py>,
    previous: &str,
    options: &Value<'py>,
    records: &List<'py>,
    entries: &Dict<'py>,
    now: f64,
) -> PyResult<(Dict<'py>, &'static str)> {
    let old = original
        .get_item("completed")?
        .map(|items| items.cast_into::<PyList>())
        .transpose()?
        .unwrap_or_else(|| PyList::empty(original.py()));
    let completed = completed_downloads(&old, records, entries)?;
    let job = resume_job(original, uid, previous, options, &completed, now)?;
    let state = if options.get_item("cookies")?.is_truthy()? {
        "uploading"
    } else {
        "queued"
    };
    Ok((job, state))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_budget, m)?)?;
    m.add_function(wrap_pyfunction!(worker_failure, m)?)?;
    m.add_function(wrap_pyfunction!(worker_waiting, m)?)?;
    m.add_function(wrap_pyfunction!(worker_track, m)?)?;
    m.add_function(wrap_pyfunction!(media_idle_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(media_stage_job, m)?)?;
    m.add_function(wrap_pyfunction!(media_retry_plan, m)?)?;
    m.add_function(wrap_pyfunction!(media_retry_manifest, m)?)?;
    Ok(())
}
