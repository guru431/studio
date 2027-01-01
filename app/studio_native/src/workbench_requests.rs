//! Планирование заданий медиатеки. Повторный запрос продолжения возвращает
//! уже созданное задание, даже если его создали во время проверки хранилища.
use crate::{
    async_task::{Io, Task, Value},
    media_requests::{
        workbench_check_job, workbench_continuation, workbench_release_check,
        workbench_release_reply,
    },
    media_runner::media_job_inputs,
    media_workbench::media_release_cache,
    workbench_upload::media_retry_stage,
    worker_operations::{workbench_manifest, workbench_retry_check},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn workbench_start_request(uid: i64, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (root, verify) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            app.getattr("operations")?.call_method1("check", (uid,))?;
            let config = app.call_method0("root")?;
            let verify = workbench_check_job(
                body.bind(py),
                config.get_item(1)?.cast()?,
                app.call_method0("config")?.cast()?,
                &app.getattr("relative")?,
                &app.getattr("fail")?,
            )?;
            Ok((config.get_item(0)?.unbind(), verify))
        })?;
        if verify {
            io.wait(|py| {
                py.import("media_workbench")?.call_method1(
                    "check_library",
                    (&request, &root, body.getattr(py, "sources")?),
                )
            })
            .await?;
        }
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let body = body.bind(py);
            let maximum = app.getattr("spool")?.getattr("UPLOAD_MAX")?.extract()?;
            app.call_method1(
                "check_queue",
                (&root, uid, media_job_inputs(body, maximum)?),
            )?;
            let job = workbench_manifest(
                uid.into_pyobject(py)?.as_any(),
                body,
                &request.bind(py).getattr("headers")?,
                &app.getattr("time")?.getattr("time")?,
                &app.getattr("os")?.getattr("environ")?,
                (
                    app.getattr("media_proxy")?,
                    app.getattr("security")?.getattr("encrypt")?,
                ),
                &app.getattr("fail")?,
            )?;
            let id = app.getattr("uuid")?.call_method0("uuid4")?.getattr("hex")?;
            let folder = root.bind(py).call_method1("joinpath", (id,))?;
            app.call_method1("stage", (folder, job)).map(Bound::unbind)
        })
    })
}

enum Continuation {
    Existing(Value, Value),
    Started(Value),
}

#[pyfunction]
fn workbench_resume_request(uid: i64, id: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (parent, worker): (Value, Value) = Python::attach(|py| {
            let app = py.import("media_workbench")?;
            app.getattr("operations")?.call_method1("check", (uid,))?;
            let owned = app.call_method1("owned", (&request, &id))?;
            workbench_retry_check(
                &owned.get_item(0)?,
                &owned.get_item(1)?,
                &app.getattr("spool")?,
                &app.getattr("fail")?,
            )?;
            app.call_method0("root")?.extract()
        })?;
        let entries = io
            .wait(|py| {
                py.import("media_workbench")?
                    .call_method1("check_library", (&request, parent))
            })
            .await?;
        let action = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let request = request.bind(py);
            let spool = app.getattr("spool")?;
            let error = app.getattr("HTTPException")?;
            let (path, original, folder, next) = workbench_continuation(
                request,
                id.bind(py),
                &app.getattr("owned")?,
                &app.getattr("continuation")?,
                &spool,
                &error,
            )?;
            if let Some(job) = next {
                return Ok(Continuation::Existing(folder.unbind(), job.unbind()));
            }
            let confirmed = request
                .getattr("headers")?
                .call_method1("get", ("x-studio-confirmed",))?
                .eq("1")?;
            app.call_method1("limits", (original.get_item("download")?, confirmed))?;
            let (job, phase) = media_retry_stage(
                &path,
                uid.into_pyobject(py)?.as_any(),
                original.cast()?,
                body.bind(py),
                worker.bind(py),
                entries.bind(py).cast()?,
                &app.getattr("media_proxy")?.getattr("server")?,
                (
                    app.getattr("check_queue")?,
                    spool.getattr("read")?,
                    app.getattr("time")?.getattr("time")?,
                ),
                &error,
            )?;
            let result = app.call_method("stage", (folder, job), Some(&obj!(py,"phase"=>phase)))?;
            Ok(Continuation::Started(result.unbind()))
        })?;
        match action {
            Continuation::Started(result) => Ok(result),
            Continuation::Existing(folder, job) => {
                io.wait(|py| {
                    py.import("asyncio")?.call_method(
                        "to_thread",
                        (
                            py.import("media_workbench")?.getattr("describe")?,
                            folder,
                            job,
                        ),
                        Some(&obj!(py,"details"=>true)),
                    )
                })
                .await
            }
        }
    })
}

#[pyfunction]
fn workbench_updates(kind: String) -> Task {
    let run = move |io: Io| async move {
        let (tool, url, cached, worker) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media_workbench")?;
            let worker = app.call_method0("root")?.get_item(1)?;
            let (tool, url, cached) = workbench_release_check(
                app.getattr("RELEASES")?.cast()?,
                &worker,
                &kind,
                py.import("clock")?.call_method0("NOW")?.extract()?,
            )?;
            Ok((tool, url, cached.map(Bound::unbind), worker.unbind()))
        })?;
        if let Some(cached) = cached {
            return Ok(cached.into_any());
        }
        let reply = io
            .wait(|py| {
                py.import("state")?.getattr("HTTP")?.call_method(
                    "get",
                    (url,),
                    Some(&obj!(py,"timeout"=>8,"follow_redirects"=>false)),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let latest = workbench_release_reply(reply.bind(py), tool)?;
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            media_release_cache(
                app.getattr("RELEASES")?.cast()?,
                worker.bind(py),
                tool,
                now,
                latest.into_pyobject(py)?.as_any(),
            )?
            .into_py_any(py)
        })
    };
    crate::processing_api::request(run, |py, error| {
        let app = py.import("media_workbench")?;
        if error.is_instance_of::<PyKeyError>(py)
            || error.is_instance_of::<PyTypeError>(py)
            || error.is_instance_of::<PyValueError>(py)
            || error.is_instance(py, &app.getattr("httpx")?.getattr("HTTPError")?)
        {
            return crate::translation_intake::fail(
                &app.getattr("HTTPException")?,
                502,
                "media_updates",
                "Не удалось проверить обновления",
            );
        }
        Err(error)
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workbench_start_request, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_resume_request, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_updates, m)?)
}
