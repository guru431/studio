//! Папки медиатеки, занятые места в очереди и выдача результатов.
use crate::{
    async_task::{Task, Value},
    gallery_requests::workbench_recording,
    media_requests::{workbench_change, workbench_library_access},
    media_runner::media_job_page,
    media_staging::owner_jobs,
    sqlite::Obj,
    workbench_jobs::queue_space,
    worker_control::expire_staged,
    worker_operations::workbench_results,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn workbench_queue(path: &Obj<'_>, uid: &Obj<'_>, inputs: u64) -> PyResult<()> {
    let py = path.py();
    let app = py.import("media_workbench")?;
    let spool = app.getattr("spool")?;
    let folders = spool.call_method1("jobs", (path,))?;
    let idle = spool.getattr("UPLOAD_IDLE")?.extract::<f64>()?;
    let now = app.getattr("time")?.getattr("time")?;
    // Во время загрузки место принадлежит запросу, даже если статус давно не обновлялся.
    expire_staged(
        &folders,
        &app.getattr("STAGED")?,
        &spool.getattr("status")?,
        |folder, file| {
            let age = now.call0()?.extract::<f64>()?
                - file
                    .call_method0("stat")?
                    .getattr("st_mtime")?
                    .extract::<f64>()?;
            if age > idle {
                folder
                    .call_method1("joinpath", ("cancel",))?
                    .call_method0("touch")?;
                spool.call_method1("write", (file, obj!(py, "state"=>"cancelled")))?;
            }
            Ok(())
        },
    )?;
    let space = app.getattr("shutil")?.getattr("disk_usage")?;
    if let Some(error) = queue_space(path, uid, inputs, &spool, &space)? {
        return Err(PyErr::from_value(app.call_method1("HTTPException", error)?));
    }
    Ok(())
}

#[pyfunction]
fn workbench_list_jobs<'py>(uid: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = uid.py();
    let app = py.import("media_workbench")?;
    let spool = app.getattr("spool")?;
    let root = spool.call_method0("root")?;
    if root.is_none() {
        return media_job_page(&PyList::empty(py));
    }
    let items = owner_jobs(
        &spool.call_method1("jobs", (root,))?,
        uid,
        &spool.getattr("read")?,
        |folder| {
            folder
                .call_method1("joinpath", ("purge",))?
                .call_method0("exists")?
                .is_truthy()
        },
        &app.getattr("describe")?,
    )?;
    media_job_page(&items)
}

#[pyfunction]
fn workbench_load_library(uid: i64, root: Value, access: Option<(Value, Value)>) -> Task {
    Task::new(move |io| async move {
        let entries = io
            .wait(|py| {
                let read = py
                    .import("media_workbench")?
                    .getattr("library")?
                    .getattr("read")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (read, root, uid))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let usage = app.getattr("library")?.getattr("usage")?;
            if let Some((request, sources)) = access {
                let checks = (
                    app.getattr("auth")?.getattr("recheck")?,
                    app.getattr("operations")?.getattr("check")?,
                    usage,
                );
                workbench_library_access(
                    request.bind(py),
                    uid,
                    entries.bind(py).cast()?,
                    sources.bind(py),
                    checks,
                    &app.getattr("fail")?,
                )?
                .into_py_any(py)
            } else {
                let result = obj!(py, "found"=>entries.is_truthy(py)?);
                result.call_method1("update", (usage.call1((entries,))?,))?;
                Ok(result.into_any().unbind())
            }
        })
    })
}

#[pyfunction]
fn workbench_browse_library(uid: i64, parent: Value, sources: Value) -> Task {
    Task::new(move |io| async move {
        let root = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            if app.getattr("spool")?.call_method0("root")?.is_none()
                && !parent.is_truthy(py)?
                && !sources.is_truthy(py)?
            {
                return Ok(None);
            }
            Ok(Some(app.call_method0("library_root")?.unbind()))
        })?;
        let Some(root) = root else {
            return Python::attach(|py| obj!(py, "available"=>false).into_py_any(py));
        };
        io.wait(|py| {
            let read = py
                .import("media_workbench")?
                .getattr("core")?
                .getattr("library_browse")?;
            py.import("asyncio")?
                .call_method1("to_thread", (read, root, uid, parent, sources))
        })
        .await
    })
}

#[pyfunction]
fn workbench_change_library(uid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("media_workbench")?;
            let name = workbench_change(
                body.bind(py),
                uid,
                &app.getattr("operations")?.getattr("check")?,
                &app.getattr("fail")?,
            )?;
            let change = app.getattr("core")?.getattr("library_change_request")?;
            py.import("asyncio")?.call_method1(
                "to_thread",
                (change, app.call_method0("library_root")?, uid, body, name),
            )
        })
        .await
    })
}

#[pyfunction]
fn workbench_download_result(request: Value, id: Value, file: Value, changed: bool) -> Task {
    Task::new(move |io| async move {
        let (path, job, names, archive) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let (path, job): (Obj, Obj) = app.call_method1("owned", (request, id))?.extract()?;
            let names =
                workbench_results(&path, &app.getattr("spool")?, false, &app.getattr("fail")?)?;
            let archive = file.is_none(py) && names.is_truthy()?;
            Ok((path.unbind(), job.unbind(), names.unbind(), archive))
        })?;
        let contents = io
            .wait(|py| {
                let core = py.import("media_workbench")?.getattr("core")?;
                let aio = py.import("asyncio")?;
                if archive {
                    aio.call_method1(
                        "to_thread",
                        (
                            core.getattr("workbench_result_archive")?,
                            path,
                            &job,
                            names,
                            changed,
                        ),
                    )
                } else {
                    aio.call_method1(
                        "to_thread",
                        (core.getattr("workbench_result_file")?, path, names, file),
                    )
                }
            })
            .await?;
        Python::attach(|py| (job, archive, contents).into_py_any(py))
    })
}

#[pyfunction]
fn workbench_transcribe_result(request: Value, id: Value, file: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("media_workbench")?;
            let (target, filename): (Obj, Obj) = app
                .call_method1("finished_file", (&request, id, file))?
                .extract()?;
            let transcripts = app.getattr("transcripts")?;
            let tools = (
                app.getattr("transcribe_type")?,
                app.getattr("quote")?,
                transcripts.clone(),
            );
            let (name, mime, conn, model, language, length) = workbench_recording(
                request.bind(py),
                &target,
                &filename,
                tools,
                &app.getattr("fail")?,
                &app.getattr("forms")?.getattr("NOT_AUDIO")?,
            )?;
            let stream = app.call_method1("result_bytes", (target,))?;
            transcripts.call_method(
                "enqueue_stream",
                (request, stream, name, mime, conn, model, language),
                Some(&obj!(py, "length"=>length)),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workbench_queue, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_list_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_load_library, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_browse_library, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_change_library, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_download_result, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_transcribe_result, m)?)
}
