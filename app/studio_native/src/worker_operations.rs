//! Запуск инструментов и выдача результатов в личный чат или проект.
use crate::{
    media_control::output_files,
    media_runner::worker_tools,
    spool_files::worker_copy_sources,
    sqlite::Obj as V,
    workbench_jobs::media_chat_save,
    worker_control::media_stage_job,
    worker_launch::{worker_edit_plan, worker_track_plan},
    worker_schedule::worker_publication,
};
use pyo3::exceptions::{PyFileNotFoundError, PyKeyError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type TrackTools<'py> = (V<'py>, V<'py>, u64);

fn child<'py>(path: &V<'py>, name: &str) -> PyResult<V<'py>> {
    path.call_method1("joinpath", (name,))
}

#[pyfunction]
fn worker_probe_tools<'py>(
    restricted: bool,
    version: &V<'py>,
    tools: &V<'py>,
    scripts: (&str, &str),
    render: &V<'py>,
) -> PyResult<D<'py>> {
    let versions = PyDict::new(version.py());
    for (name, program, flag) in [
        ("ffmpeg", "ffmpeg", "-version"),
        ("yt-dlp", "yt-dlp", "--version"),
        ("deno", "deno", "--version"),
        ("vot", "vot-cli-live", "--version"),
    ] {
        versions.set_item(name, version.call1((program, flag))?)?;
    }
    let installed = |folder: &str, file: &str| {
        tools
            .call_method1("joinpath", (folder, file))?
            .call_method0("is_file")?
            .is_truthy()
    };
    let ready = installed("ffmpeg", scripts.0)? && installed("yt-dlp", scripts.1)?;
    worker_tools(
        restricted,
        &versions,
        ready,
        render.call_method0("exists")?.is_truthy()?,
    )
}

#[pyfunction]
fn worker_tracks<'py>(
    path: &V<'py>,
    opts: &D<'py>,
    binary: &str,
    spool: &V<'py>,
    tools: TrackTools<'py>,
) -> PyResult<(L<'py>, D<'py>)> {
    let work = spool.call_method1("work", (path,))?;
    let files = spool.call_method1("files", (child(&work, "inputs")?,))?;
    let inputs = path
        .py()
        .import("builtins")?
        .call_method1("sorted", (files,))?;
    worker_track_plan(
        &child(path, "run")?,
        &child(&work, "output")?,
        inputs.cast()?,
        opts,
        binary,
        tools,
    )
}

#[pyfunction]
fn worker_edit_setup<'py>(
    path: &V<'py>,
    opts: &V<'py>,
    services: &V<'py>,
    binary: &str,
    track: &V<'py>,
    tools: (V<'py>, &str),
    adapters: Pair<'py>,
) -> PyResult<(L<'py>, D<'py>)> {
    let editing = opts.is_truthy()?;
    if editing && opts.call_method1("get", ("operation",))?.is_truthy()? {
        return track.call1((path, opts, binary))?.extract();
    }
    let (folder, script) = tools;
    let (copytree, work) = adapters;
    let run = child(path, "run")?;
    copytree.call1((child(&folder, "ffmpeg")?, &run))?;
    let actual = if editing {
        work.call1((path,))?
    } else {
        path.py().None().into_bound(path.py())
    };
    worker_edit_plan(&run, &actual, opts, services, binary, script)
}

#[pyfunction]
fn worker_stage_sources(
    path: &V<'_>,
    job: &V<'_>,
    spool: &V<'_>,
    library: &V<'_>,
    copy: &V<'_>,
) -> PyResult<()> {
    stage_inputs(path, job, spool, library, Some(copy))
}

#[pyfunction]
fn worker_prepare_sources(path: &V<'_>, job: &V<'_>) -> PyResult<()> {
    let py = path.py();
    let spool = py.import("media_spool")?;
    let library = py.import("media_library")?;
    stage_inputs(path, job, &spool, &library, None)
}

fn stage_inputs(
    path: &V<'_>,
    job: &V<'_>,
    spool: &V<'_>,
    library: &V<'_>,
    copy: Option<&V<'_>>,
) -> PyResult<()> {
    if !job.call_method1("get", ("sources",))?.is_truthy()? {
        return Ok(());
    }
    let root = path.getattr("parent")?;
    let entries = library.call_method1("read", (&root, job.get_item("owner")?))?;
    let inputs = child(&spool.call_method1("work", (path,))?, "inputs")?;
    if let Some(copy) = copy {
        return worker_copy_sources(job, entries.cast()?, &inputs, &root, library, copy);
    }
    let cancel = child(path, "cancel")?;
    let usage = path.py().import("shutil")?.getattr("disk_usage")?;
    crate::spool_files::copy_sources(
        job,
        entries.cast()?,
        &inputs,
        &root,
        library,
        |source, target| {
            crate::worker_files::worker_input_file(
                source.extract()?,
                target,
                cancel.extract()?,
                &usage,
                spool.getattr("DISK_FLOOR")?.extract()?,
            )
        },
    )
}

#[pyfunction]
fn worker_outputs<'py>(path: &V<'py>, spool: &V<'py>) -> PyResult<L<'py>> {
    let py = path.py();
    let output = child(&spool.call_method1("work", (path,))?, "output")?;
    let root = output.call_method0("resolve")?;
    let results = PyList::empty(py);
    let mut batch = PyList::empty(py);
    for file in spool.call_method1("files", (&output,))?.try_iter()? {
        let file = file?;
        if file
            .call_method0("resolve")?
            .call_method1("is_relative_to", (&root,))?
            .is_truthy()?
        {
            let parts = file
                .call_method1("relative_to", (&output,))?
                .getattr("parts")?;
            batch.append((file, parts))?;
        }
        // Не удерживаем дерево временных файлов большой загрузки.
        if batch.len() == 256 {
            results.call_method1("extend", (output_files(&batch)?,))?;
            batch = PyList::empty(py);
        }
    }
    if results.is_empty() {
        return output_files(&batch);
    }
    results.call_method1("extend", (output_files(&batch)?,))?;
    results.call_method("sort", (), Some(&obj!(py,"key"=>py.get_type::<PyString>())))?;
    Ok(results)
}

#[pyfunction]
pub(super) fn worker_output_records<'py>(
    job: &V<'py>,
    data: &D<'py>,
    outputs: &V<'py>,
    failed: bool,
    reason: &str,
    archives: &D<'py>,
) -> PyResult<(L<'py>, D<'py>, String, bool)> {
    let output = child(&job.getattr("data")?, "output")?;
    let relative = PyList::empty(job.py());
    for file in outputs.try_iter()? {
        let file = file?;
        let name = file
            .call_method1("relative_to", (&output,))?
            .call_method0("as_posix")?;
        relative.append((file, name))?;
    }
    worker_publication(job, data, &relative, failed, reason, archives)
}

#[pyfunction]
pub(super) fn worker_problem(
    exc: &V<'_>,
    failed: bool,
    full: &V<'_>,
    space_errors: &V<'_>,
) -> PyResult<(bool, &'static str)> {
    if exc.is_instance(full)? {
        return Ok((failed, "space"));
    }
    if exc.is_instance_of::<PyKeyError>() || exc.is_instance_of::<PyFileNotFoundError>() {
        return Ok((failed, "missing"));
    }
    if exc.is_instance_of::<PyOSError>() {
        let space = space_errors.contains(exc.getattr("errno")?)?;
        return Ok((failed, if space { "space" } else { "worker" }));
    }
    Ok((true, "worker"))
}

#[pyfunction]
pub(super) fn worker_confirm_start(folder: &V<'_>, allowed: &V<'_>) -> PyResult<bool> {
    let cancel = child(folder, "cancel")?;
    match allowed.extract::<Option<bool>>()? {
        Some(true) => return Ok(!cancel.call_method0("exists")?.is_truthy()?),
        Some(false) => {
            if let Err(e) = cancel.call_method0("touch") {
                if !e.is_instance_of::<PyFileNotFoundError>(folder.py()) {
                    return Err(e);
                }
            }
        }
        None => (),
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn worker_doctor<'py>(tools: &V<'py>, script: &str) -> PyResult<(L<'py>, D<'py>)> {
    let py = tools.py();
    let program = tools.call_method1("joinpath", ("yt-dlp", script))?.str()?;
    let argv = PyList::new(
        py,
        [
            PyString::new(py, "/bin/bash"),
            program,
            PyString::new(py, "--doctor"),
        ],
    )?;
    Ok((PyList::new(py, [argv])?, PyDict::new(py)))
}

#[pyfunction]
pub(super) fn worker_process_log<'py>(path: &V<'py>) -> PyResult<V<'py>> {
    child(path, "run")?.call_method(
        "mkdir",
        (),
        Some(&obj!(path.py(),"mode"=>0o700,"exist_ok"=>true)),
    )?;
    child(path, "log.txt")?.call_method1("open", ("xb",))
}

#[pyfunction]
pub(super) fn workbench_manifest<'py>(
    uid: &V<'py>,
    body: &V<'py>,
    headers: &V<'py>,
    now: &V<'py>,
    environment: &V<'py>,
    services: Pair<'py>,
    fail: &V<'py>,
) -> PyResult<D<'py>> {
    let py = uid.py();
    let (proxy, encrypt) = services;
    let job = body
        .call_method("model_dump", (), Some(&obj!(py,"mode"=>"json")))?
        .cast_into::<PyDict>()?;
    let created = now.call0()?;
    let confirmed = headers
        .call_method1("get", ("x-studio-confirmed",))?
        .eq("1")?;
    let url = media_stage_job(
        &job,
        uid,
        &created,
        confirmed,
        environment,
        &proxy.getattr("personal_sealed")?,
        &proxy.getattr("server")?,
    );
    match url {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            fail.call1(e.value(py).getattr("args")?.cast::<PyTuple>()?)?;
            return Err(e);
        }
        Ok(Some(url)) if url.is_truthy()? => {
            job.set_item(
                "proxy_sealed",
                encrypt.call1((url,))?.call_method1("decode", ("ascii",))?,
            )?;
        }
        other => {
            other?;
        }
    }
    Ok(job)
}

#[pyfunction]
pub(super) fn workbench_retry_check(
    folder: &V<'_>,
    original: &V<'_>,
    spool: &V<'_>,
    fail: &V<'_>,
) -> PyResult<()> {
    if !original.call_method1("get", ("download",))?.is_truthy()?
        || !spool.getattr("INTERRUPTED")?.contains(
            spool
                .call_method1("status", (folder,))?
                .call_method1("get", ("state",))?,
        )?
    {
        fail.call1((409, "media_state", "Это задание нельзя продолжить"))?;
    }
    Ok(())
}

#[pyfunction]
fn workbench_upload_check(
    path: &V<'_>,
    staged: &V<'_>,
    status: &V<'_>,
    fail: &V<'_>,
) -> PyResult<()> {
    if !status
        .call1((path,))?
        .call_method1("get", ("state",))?
        .eq("uploading")?
        || staged.contains(path)?
    {
        fail.call1((
            409,
            "media_state",
            "Файлы этого задания уже приняты или загружаются",
        ))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workbench_results<'py>(
    path: &V<'py>,
    spool: &V<'py>,
    complete: bool,
    fail: &V<'py>,
) -> PyResult<V<'py>> {
    let py = path.py();
    let state = spool
        .call_method1("status", (path,))?
        .call_method1("get", ("state",))?;
    if complete {
        if !state.eq("done")? {
            fail.call1((409, "media_state", "Результат ещё не готов"))?;
        }
    } else if !state.eq("done")? && !state.eq("failed")? && !state.eq("cancelled")? {
        fail.call1((409, "media_state", "Задание ещё выполняется"))?;
    }
    spool.call_method1("read", (child(path, "files.json")?, PyList::empty(py)))
}

#[pyfunction]
pub(super) fn workbench_destination<'py>(
    uid: i64,
    body: &V<'py>,
    raw: &V<'py>,
    access: Pair<'py>,
    files: &V<'py>,
    preview: &V<'py>,
    transcribe: &V<'py>,
) -> PyResult<Pair<'py>> {
    let py = body.py();
    let id = body.getattr("id")?;
    if body.getattr("kind")?.eq("chat")? {
        access.0.call1((uid, id))?;
    } else {
        access.1.call((uid, id), Some(&obj!(py,"write"=>true)))?;
    }
    let name = files.call_method1("_source_name", (raw,))?;
    let kind = preview.call_method1("preview_kind", (&name,))?;
    let typed = transcribe.call1((&name,))?;
    let mime = if typed.is_truthy()? {
        typed
    } else if preview
        .getattr("PREVIEW_MEDIA")?
        .call_method0("values")?
        .contains(&kind)?
    {
        kind
    } else {
        "application/octet-stream".into_pyobject(py)?.into_any()
    };
    Ok((name, mime))
}

#[pyfunction]
pub(super) fn workbench_deliver<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    body: &V<'py>,
    saved: Triple<'py>,
    access: Triple<'py>,
    files: &V<'py>,
    creation: Pair<'py>,
) -> PyResult<Option<D<'py>>> {
    let py = db.py();
    let (chat, project, fail) = access;
    let (mid, name, mime) = saved;
    let id = body.getattr("id")?;
    if body.getattr("kind")?.eq("project")? {
        project.call((uid, &id), Some(&obj!(py,"write"=>true)))?;
        let available = files.call_method1("_available_name", (&id, py.None(), name))?;
        let item = files
            .call_method1("_insert", (uid, id, py.None(), &available, &mid))?
            .cast_into::<PyDict>()?
            .copy()?;
        item.set_item("name", available)?;
        item.set_item("media_id", mid)?;
        return Ok(Some(item));
    }
    chat.call1((uid, &id))?;
    let item = media_chat_save(db, uid, &id, &mid, (name, mime), &creation.0, &creation.1)?;
    if item.is_none() {
        fail.call1((404, "not_found", "Файл не найден"))?;
    }
    Ok(item)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_probe_tools, m)?)?;
    m.add_function(wrap_pyfunction!(worker_tracks, m)?)?;
    m.add_function(wrap_pyfunction!(worker_edit_setup, m)?)?;
    m.add_function(wrap_pyfunction!(worker_stage_sources, m)?)?;
    m.add_function(wrap_pyfunction!(worker_prepare_sources, m)?)?;
    m.add_function(wrap_pyfunction!(worker_outputs, m)?)?;
    m.add_function(wrap_pyfunction!(worker_output_records, m)?)?;
    m.add_function(wrap_pyfunction!(worker_problem, m)?)?;
    m.add_function(wrap_pyfunction!(worker_confirm_start, m)?)?;
    m.add_function(wrap_pyfunction!(worker_doctor, m)?)?;
    m.add_function(wrap_pyfunction!(worker_process_log, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_manifest, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_retry_check, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_upload_check, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_results, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_destination, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_deliver, m)?)?;
    Ok(())
}
