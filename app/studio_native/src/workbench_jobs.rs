//! Допуск медиа, подготовка рабочего каталога, результаты и остановка заданий.
use crate::audio_wire::audio_job_plan;
use crate::broker_policy::broker_service_policy;
use crate::downloads::{download_page, download_view};
use crate::media_retry::{ACTIVE_LIMIT, media_admission};
use crate::media_runner::{media_job_log, media_job_space, media_resume_info};
use crate::media_staging::{media_active, media_download_proxy, media_owned};
use crate::media_workbench::{media_chat_record, media_result_name_at, media_upload_limit};
use crate::sqlite::{Db, Obj};
use crate::worker_control::media_idle_uploads;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyIndexError, PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;
type Adapters<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn child<'py>(path: &Obj<'py>, key: &str) -> PyResult<Obj<'py>> {
    path.call_method1("joinpath", (key,))
}
fn exists(path: &Obj<'_>, key: &str) -> PyResult<bool> {
    child(path, key)?.call_method0("exists")?.is_truthy()
}

#[pyfunction]
pub(super) fn media_verify_job<'py>(
    root: &Obj<'py>,
    ident: &str,
    uid: &Obj<'py>,
    spool: &Obj<'py>,
    metadata: &Obj<'py>,
) -> PyResult<Option<Pair<'py>>> {
    if root.is_none()
        || !spool
            .getattr("IDENT")?
            .call_method1("fullmatch", (ident,))?
            .is_truthy()?
    {
        return Ok(None);
    }
    let path = child(root, ident)?;
    let job = spool.call_method1("read", (child(&path, "job.json")?, PyDict::new(root.py())))?;
    if media_owned(job.cast()?, metadata.call1((&path,))?.cast()?, uid)? && !exists(&path, "purge")?
    {
        return Ok(Some((path, job)));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn media_proxy_policy<'py>(
    path: &Obj<'py>,
    status: &Dict<'py>,
    metadata: &Obj<'py>,
    proxy: &Obj<'py>,
    proxy_type: &Obj<'py>,
    settings: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !status.call_method1("get", ("state",))?.eq("running")? {
        return Err(PyValueError::new_err("inactive job"));
    }
    let job = metadata.call1((path,))?;
    let py = path.py();
    if job.call_method1("get", ("kind",))?.eq("download")? {
        let target = media_download_proxy(
            &job,
            status,
            &proxy.getattr("server")?,
            &proxy.getattr("personal_sealed")?,
            &proxy.getattr("unseal")?,
            proxy_type,
        )?;
        return (py.None(), target, PyDict::new(py)).into_bound_py_any(py);
    }
    broker_service_policy(job.cast()?, &settings.call0()?)?.into_bound_py_any(py)
}

#[pyfunction]
fn media_job_view<'py>(
    path: &Obj<'py>,
    job: &Dict<'py>,
    details: bool,
    offset: usize,
    spool: &Obj<'py>,
    adapters: Adapters<'py>,
) -> PyResult<Dict<'py>> {
    let py = path.py();
    let (read_library, media_type, continuation, read_log) = adapters;
    let info = spool
        .call_method1("status", (path,))?
        .cast_into::<PyDict>()?;
    let active = spool.getattr("ACTIVE")?;
    let cancelled =
        active.contains(info.call_method1("get", ("state",))?)? && exists(path, "cancel")?;
    let result = download_view(
        path.getattr("name")?.extract()?,
        job,
        &info,
        &active,
        cancelled,
        details,
    )?;
    if !details {
        return Ok(result);
    }
    let read = spool.getattr("read")?;
    let fallback = info.call_method1("get", ("files", PyList::empty(py)))?;
    let files = read
        .call1((child(path, "files.json")?, fallback))?
        .cast_into::<PyList>()?;
    let assets = read.call1((child(path, "assets.json")?,))?;
    let entries = if assets.is_none() {
        py.None().into_bound(py)
    } else {
        read_library.call1((path.getattr("parent")?, job.as_any().get_item("owner")?))?
    };
    let changes = read.call1((child(path, "changes.json")?, PyList::empty(py)))?;
    download_page(
        &result,
        &info,
        &files,
        &assets,
        &entries,
        offset,
        changes.cast()?,
        &media_type,
    )?;
    if job.call_method1("get", ("download",))?.is_truthy()?
        && spool
            .getattr("INTERRUPTED")?
            .contains(result.call_method1("get", ("state",))?)?
    {
        let untracked = !files.is_empty()
            && !child(path, "downloaded.json")?
                .call_method0("is_file")?
                .is_truthy()?;
        let following = continuation.call1((path,))?;
        let ready = child(&following, "status.json")?
            .call_method0("is_file")?
            .is_truthy()?
            && !exists(&following, "purge")?;
        let next = if ready {
            following.getattr("name")?
        } else {
            py.None().into_bound(py)
        };
        result.set_item("resume", media_resume_info(job, untracked, &next)?)?;
    }
    media_job_log(
        &result,
        job.as_any().get_item("kind")?.extract()?,
        read_log.call1((path,))?.extract()?,
    )?;
    Ok(result)
}

#[pyfunction]
fn media_check_queue<'py>(
    path: &Obj<'py>,
    uid: &Obj<'py>,
    inputs: u64,
    spool: &Obj<'py>,
    staged: &Obj<'py>,
    adapters: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<(u16, Dict<'py>)>> {
    let (age, cancel, storage) = adapters;
    let status = spool.getattr("status")?;
    let jobs = spool.getattr("jobs")?;
    media_idle_uploads(
        &jobs.call1((path,))?,
        staged,
        &status,
        &age,
        spool.getattr("UPLOAD_IDLE")?.extract()?,
        &cancel,
    )?;
    queue_space(path, uid, inputs, spool, &storage)
}

pub(super) fn queue_space<'py>(
    path: &Obj<'py>,
    uid: &Obj<'py>,
    inputs: u64,
    spool: &Obj<'py>,
    storage: &Obj<'py>,
) -> PyResult<Option<(u16, Dict<'py>)>> {
    let py = path.py();
    let status = spool.getattr("status")?;
    let jobs = spool.getattr("jobs")?;
    let active = media_active(&jobs.call1((path,))?, &status, &spool.getattr("ACTIVE")?)?;
    let owners = PyList::empty(py);
    if active.len() < ACTIVE_LIMIT {
        for row in &active {
            let manifest = child(&row.get_item(0)?, "job.json")?;
            let job = spool.call_method1("read", (manifest, PyDict::new(py)))?;
            owners.append(job.call_method1("get", ("owner",))?)?;
        }
    }
    if media_admission(&active, &owners, uid)? {
        return Ok(Some((
            409,
            obj!(py,"code"=>"media_queue","message"=>"Очередь медиа заполнена"),
        )));
    }
    // URL-задания резервируют только метаданные. Во время обработки диск проверяет воркер.
    let reserve = if inputs > 0 {
        spool.call_method1("reservation", (active,))?.extract()?
    } else {
        0
    };
    let free = storage
        .call1((spool.call_method1("storage", (path,))?,))?
        .getattr("free")?
        .extract()?;
    let floor = spool.getattr("DISK_FLOOR")?.extract()?;
    Ok(media_job_space(py, floor, reserve, inputs, free)?.map(|error| (507, error)))
}

#[pyfunction]
pub(super) fn media_upload_plan<'py>(
    path: &Obj<'py>,
    job: &Obj<'py>,
    spool: &Obj<'py>,
    file_max: usize,
    filename: &Obj<'py>,
    fail: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = path.py();
    let kind = job.get_item("kind")?;
    if kind.eq("edit")? {
        let work = spool.call_method1("work", (path,))?;
        let inputs = child(&work, "inputs")?;
        let target = inputs.call_method1("joinpath", (filename.call0()?,))?;
        let have = spool
            .call_method1("files", (inputs,))?
            .try_iter()?
            .collect::<PyResult<Vec<_>>>()?;
        let replacing = have.len() >= file_max && target.call_method0("exists")?.is_truthy()?;
        let sizes = PyList::empty(py);
        if have.len() < file_max || replacing {
            for item in &have {
                if !item.eq(&target)? {
                    sizes.append(item.call_method0("stat")?.getattr("st_size")?)?;
                }
            }
        }
        let max = spool.getattr("UPLOAD_MAX")?.extract()?;
        let Some(limit) = media_upload_limit(max, file_max, have.len(), replacing, &sizes)? else {
            return fail.call1((413, "media_files", "Слишком много исходных файлов"));
        };
        return (
            target,
            child(&work, ".upload")?,
            limit,
            spool.getattr("DISK_FLOOR")?,
        )
            .into_bound_py_any(py);
    }
    if kind.eq("download")? && job.get_item("download")?.get_item("cookies")?.is_truthy()? {
        let limit = spool.getattr("COOKIE_MAX")?;
        return (
            child(path, "cookies.txt")?,
            child(path, ".upload")?,
            &limit,
            &limit,
        )
            .into_bound_py_any(py);
    }
    fail.call1((422, "media_input", "Этому заданию не нужны исходные файлы"))
}

#[pyfunction]
pub(super) fn media_stop_job(
    path: &Obj<'_>,
    uploading_only: bool,
    staged: &Obj<'_>,
    spool: &Obj<'_>,
    broker: &Obj<'_>,
) -> PyResult<()> {
    let status = || {
        spool
            .call_method1("status", (path,))?
            .call_method1("get", ("state",))
    };
    if uploading_only && !status()?.eq("uploading")? {
        return Ok(());
    }
    if spool.getattr("ACTIVE")?.contains(status()?)? {
        child(path, "cancel")?.call_method0("touch")?;
        if !broker.is_none() {
            broker.call_method1("cancel", (path.getattr("name")?,))?;
        }
        // За промежуточную запись при загрузке отвечает сам обработчик PUT.
        if matches!(status()?.extract::<&str>(), Ok("queued" | "uploading"))
            && !staged.contains(path)?
        {
            spool.call_method1(
                "write",
                (
                    child(path, "status.json")?,
                    obj!(path.py(),"state"=>"cancelled"),
                ),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_result_file<'py>(
    path: &Obj<'py>,
    names: &Obj<'py>,
    index: &Obj<'py>,
    read: &Obj<'py>,
    asset: &Obj<'py>,
    output: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some(filename) = media_result_name_at(names, index)? else {
        return Ok(None);
    };
    let ids = read.call1((child(path, "assets.json")?,))?;
    let py = path.py();
    if ids.is_none() {
        let target = output.call1((path, names.get_item(index)?))?;
        return Ok(Some((target, filename).into_bound_py_any(py)?));
    }
    let stored = || {
        let owner = read.call1((child(path, "job.json")?,))?.get_item("owner")?;
        asset.call1((path.getattr("parent")?, owner, ids.get_item(index)?))
    };
    match stored() {
        Err(e) if e.is_instance_of::<PyKeyError>(py) || e.is_instance_of::<PyIndexError>(py) => {
            Ok(None)
        }
        result => result.map(Some),
    }
}

#[pyfunction]
pub(super) fn media_chat_save<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    mid: &Obj<'py>,
    fields: Pair<'py>,
    new_id: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let row = db.one(
        "SELECT size FROM media WHERE id = ? AND user_id = ?",
        (mid, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    let id = new_id.call0()?.getattr("hex")?;
    let (sql, args, item) = media_chat_record(
        &id,
        chat,
        uid,
        &fields.0,
        &fields.1,
        &row.get_item(0)?,
        mid,
        &now.call0()?,
    )?;
    db.run(sql, args)?;
    Ok(Some(item))
}

#[pyfunction]
fn audio_stage_files(
    path: &Obj<'_>,
    sources: &Obj<'_>,
    count_max: usize,
    size_max: u64,
    copy: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<()> {
    stage_audio_sources(
        path,
        sources,
        count_max,
        size_max,
        error,
        |source, target, remaining| copy.call1((source, target, remaining))?.extract(),
    )?;
    Ok(())
}

pub(super) fn stage_audio_sources(
    path: &Obj<'_>,
    sources: &Obj<'_>,
    count_max: usize,
    size_max: u64,
    error: &Obj<'_>,
    copy: impl Fn(&Obj<'_>, &Obj<'_>, u64) -> PyResult<Option<u64>>,
) -> PyResult<usize> {
    let count = sources.len()?;
    if !(1..=count_max).contains(&count) {
        return Err(PyErr::from_value(error.call0()?));
    }
    let mut total = 0u128;
    for source in sources.try_iter()? {
        total += u128::from(
            source?
                .call_method0("stat")?
                .getattr("st_size")?
                .extract::<u64>()?,
        );
    }
    if total > u128::from(size_max) {
        return Err(PyErr::from_value(error.call0()?));
    }
    let mut remaining = size_max;
    for (index, source) in sources.try_iter()?.enumerate() {
        let target = child(path, &index.to_string())?;
        let Some(left) = copy(&source?, &target, remaining)? else {
            return Err(PyErr::from_value(error.call0()?));
        };
        remaining = left;
    }
    Ok(count)
}

#[pyfunction]
fn audio_worker_job<'py>(
    root: &Obj<'py>,
    message: &Obj<'py>,
    types: &Dict<'py>,
    maximum: usize,
) -> PyResult<Obj<'py>> {
    let plan = audio_job_plan(root, message, types, maximum)?;
    let folder = plan.get_item(0)?;
    if !folder.eq(folder.call_method0("resolve")?)?
        || !folder.call_method0("is_dir")?.is_truthy()?
    {
        return Err(PyValueError::new_err("audio directory"));
    }
    for source in plan.get_item(2)?.try_iter()? {
        let source = source?;
        if source.call_method0("is_symlink")?.is_truthy()?
            || !source.call_method0("is_file")?.is_truthy()?
        {
            return Err(PyValueError::new_err("audio input"));
        }
    }
    Ok(plan)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_verify_job, m)?)?;
    m.add_function(wrap_pyfunction!(media_proxy_policy, m)?)?;
    m.add_function(wrap_pyfunction!(media_job_view, m)?)?;
    m.add_function(wrap_pyfunction!(media_check_queue, m)?)?;
    m.add_function(wrap_pyfunction!(media_upload_plan, m)?)?;
    m.add_function(wrap_pyfunction!(media_stop_job, m)?)?;
    m.add_function(wrap_pyfunction!(media_result_file, m)?)?;
    m.add_function(wrap_pyfunction!(media_chat_save, m)?)?;
    m.add_function(wrap_pyfunction!(audio_stage_files, m)?)?;
    m.add_function(wrap_pyfunction!(audio_worker_job, m)?)?;
    Ok(())
}
