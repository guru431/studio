//! Запуск сервисов изолированного воркера и сквозное выполнение их операций.
use crate::{
    async_task::{Io, Task, Value},
    audio_worker::AudioTransfer,
    processing_flows::processing_workers::{
        exchange_audio, run_office_steps, supervise, watch_client,
    },
};
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn worker_maintain_jobs(
    app: &crate::sqlite::Obj<'_>,
    root: &crate::sqlite::Obj<'_>,
    startup: bool,
) -> PyResult<()> {
    use crate::worker_runtime::{
        worker_cancel_staged, worker_expire_audio, worker_restore_library,
    };
    let now = app
        .getattr("time")?
        .call_method0("time")?
        .extract::<f64>()?;
    let rmtree = app.getattr("shutil")?.getattr("rmtree")?;
    let directory = root.call_method1(
        "joinpath",
        (app.getattr("audio_worker")?.getattr("DIRECTORY")?,),
    )?;
    let lifetime = app
        .getattr("audio")?
        .getattr("TIMEOUT_SEC")?
        .extract::<f64>()?
        + 60.;
    worker_expire_audio(&directory, now, lifetime, &rmtree)?;
    let spool = app.getattr("spool")?;
    let read = spool.getattr("read")?;
    let work = spool.getattr("work")?;
    let library = app.getattr("library")?;
    crate::worker_recovery::restore_jobs(
        &spool.call_method1("jobs", (root,))?,
        startup,
        now,
        &spool,
        |path, job, status, snapshots| {
            worker_restore_library(path, job, status, snapshots, &read, &library)
        },
        &app.getattr("cleanup")?,
        |path| worker_cancel_staged(path, &work, &rmtree),
    )
}

async fn stop_service(io: &Io, server: Option<Value>) -> PyResult<()> {
    if let Some(server) = server {
        io.wait(|py| {
            server.call_method0(py, "close")?;
            server.bind(py).call_method0("wait_closed")
        })
        .await?;
    }
    Ok(())
}

#[pyfunction]
fn worker_run_services(app: Value, root: Value, queue: Value, stop: Value) -> Task {
    Task::new(move |io| async move {
        let office = match io
            .wait(|py| {
                app.bind(py)
                    .getattr("office_preview")?
                    .call_method1("start", (&root,))
            })
            .await
        {
            Err(e) if Python::attach(|py| e.is_instance_of::<PyOSError>(py)) => {
                Python::attach(|py| {
                    let name = e.value(py).get_type().name()?;
                    py.import("builtins")?
                        .call_method(
                            "print",
                            ("Office preview unavailable:", name),
                            Some(&obj!(py, "flush"=>true)),
                        )
                        .map(drop)
                })?;
                None
            }
            result => {
                let server = result?;
                Python::attach(|py| (!server.is_none(py)).then_some(server))
            }
        };
        let mut audio = None;
        let result = async {
            let sound = io
                .wait(|py| {
                    app.bind(py)
                        .getattr("audio_worker")?
                        .call_method1("start", (root,))
                })
                .await?;
            audio = Python::attach(|py| (!sound.is_none(py)).then_some(sound));
            supervise(
                io.clone(),
                app,
                Python::attach(|py| queue.clone_ref(py)),
                stop,
            )
            .await
        }
        .await;
        // При сбое второго сервиса первый уже мог принять соединения.
        let first = stop_service(&io, office).await;
        let second = stop_service(&io, audio).await;
        let active = Python::attach(|py| queue.getattr(py, "task"))?;
        if Python::attach(|py| active.is_truthy(py))? {
            io.wait(|py| {
                active.call_method0(py, "cancel")?;
                py.import("asyncio")?.call_method(
                    "gather",
                    (active,),
                    Some(&obj!(py, "return_exceptions"=>true)),
                )
            })
            .await?;
        }
        first?;
        second?;
        result
    })
}

#[pyfunction]
fn office_render_job(
    folder: Value,
    directory: Value,
    data: Value,
    suffix: Value,
    target: Value,
    binary: String,
    sandbox: String,
) -> Task {
    Task::new(move |io| async move {
        let plan = io
            .wait(|py| {
                let app = py.import("office_preview")?;
                let runner = (
                    app.getattr("sys")?.getattr("executable")?,
                    sandbox,
                    app.getattr("LIMIT")?,
                    app.getattr("RESTART")?,
                );
                let settings = (
                    app.getattr("BOOKS")?,
                    app.getattr("OCR_LANGS")?,
                    app.getattr("PROFILE")?,
                    app.getattr("os")?.getattr("defpath")?,
                );
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        app.getattr("core")?.getattr("office_preview_plan")?,
                        &directory,
                        data,
                        suffix,
                        target,
                        binary,
                        runner,
                        settings,
                    ),
                )
            })
            .await?;
        let (target, empty_djvu, steps, env): (Value, Value, Value, Value) =
            Python::attach(|py| plan.extract(py))?;
        run_office_steps(io.clone(), steps, env, folder).await?;
        io.wait(|py| {
            let app = py.import("office_preview")?;
            py.import("asyncio")?.call_method1(
                "to_thread",
                (
                    app.getattr("core")?.getattr("office_preview_result")?,
                    directory,
                    target,
                    app.getattr("media_spool")?.getattr("open_regular")?,
                    app.getattr("LIMIT")?,
                    app.getattr("PreviewError")?,
                    empty_djvu,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn audio_submit_recording(
    path: Value,
    socket: Value,
    operation: Value,
    sources: Value,
    destination: Value,
    options: Value,
) -> Task {
    Task::new(move |io| async move {
        let transfer = Python::attach(|py| {
            let worker = py.import("audio_worker")?;
            Py::new(
                py,
                AudioTransfer::new(
                    path.clone_ref(py),
                    operation,
                    worker.getattr("RESULT_MAX")?.extract()?,
                    worker.getattr("audio")?.getattr("AudioError")?.unbind(),
                ),
            )
        })?;
        let handle = Python::attach(|py| transfer.clone_ref(py).into_any());
        let result =
            exchange_audio(io.clone(), handle, socket, sources, destination, options).await;
        // После отправки до успешного подтверждения удалять каталог может только воркер.
        if Python::attach(|py| transfer.try_borrow(py).map(|state| state.cleanup()))? {
            io.wait(|py| {
                let rmtree = py
                    .import("audio_worker")?
                    .getattr("shutil")?
                    .getattr("rmtree")?;
                py.import("audio")?
                    .call_method1("file_io", (rmtree, path, true))
            })
            .await?;
        }
        result
    })
}

#[pyfunction]
fn audio_serve_recording(root: Value, binary: Value, reader: Value) -> Task {
    Task::new(move |io| async move {
        let message = io
            .wait(|py| reader.bind(py).call_method0("readline"))
            .await?;
        let (work, disconnected, folder) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("audio_worker")?;
            let job = app.call_method1("_job", (root, message))?;
            let folder = job.get_item(0)?;
            let runner = py
                .import("functools")?
                .call_method1("partial", (app.getattr("_run")?, &folder, binary))?;
            let options = job.get_item(4)?;
            let options = options.cast::<PyDict>()?.copy()?;
            options.set_item("runner", runner)?;
            let create = py.import("asyncio")?.getattr("create_task")?;
            let convert = app.getattr("audio")?.call_method(
                "transcode",
                (job.get_item(1)?, job.get_item(2)?, job.get_item(3)?),
                Some(&options),
            )?;
            let work = create.call1((convert,))?;
            let disconnected = create.call1((reader.call_method1(py, "read", (1,))?,))?;
            Ok((work.unbind(), disconnected.unbind(), folder.unbind()))
        })?;
        watch_client(&io, work, disconnected, Some(folder)).await
    })
}

#[pyfunction]
fn audio_join_parts(parts: Value, destination: Value) -> Task {
    Task::new(move |io| async move {
        let compatible = io
            .wait(|py| {
                let app = py.import("audio")?;
                app.call_method1(
                    "file_io",
                    (app.getattr("core")?.getattr("audio_mp3_files")?, &parts),
                )
            })
            .await?;
        io.wait(|py| {
            let app = py.import("audio")?;
            if compatible.is_truthy(py)? {
                app.call_method1("_operate", ("concat", parts, destination))
            } else {
                app.call_method1("mp3_of", (parts, destination))
            }
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_maintain_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(worker_run_services, m)?)?;
    m.add_function(wrap_pyfunction!(office_render_job, m)?)?;
    m.add_function(wrap_pyfunction!(audio_submit_recording, m)?)?;
    m.add_function(wrap_pyfunction!(audio_serve_recording, m)?)?;
    m.add_function(wrap_pyfunction!(audio_join_parts, m)?)
}
