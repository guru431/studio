//! Запуск изолированной утилиты, опрос бюджета и завершение всей группы процессов.
use crate::{
    async_task::{Io, Task, Value},
    sqlite::Obj,
    worker_process::worker_process_args,
    worker_runtime::poll_worker,
    worker_schedule::{WorkerPipe, WorkerSchedule},
};
use pyo3::exceptions::{PyProcessLookupError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn worker_drain_pipe(
    app: Value,
    job: Value,
    reader: Value,
    stream: Value,
    position: (usize, usize),
) -> Task {
    Task::new(move |io| async move {
        let mut output = WorkerPipe::new();
        loop {
            let block = io
                .wait(|py| reader.bind(py).call_method1("read", (4096,)))
                .await?;
            let eof = Python::attach(|py| -> PyResult<_> {
                let bytes = block.bind(py).extract::<&[u8]>()?;
                output.consume(
                    bytes,
                    job.bind(py),
                    stream.bind(py),
                    position,
                    &app.bind(py).getattr("shutil")?.getattr("disk_usage")?,
                    &app.bind(py).getattr("time")?.getattr("monotonic")?,
                )?;
                Ok(bytes.is_empty())
            })?;
            if eof {
                return Ok(Python::attach(|py| py.None()));
            }
        }
    })
}

pub(super) fn cancelled(path: &Obj<'_>) -> PyResult<bool> {
    path.call_method1("joinpath", ("cancel",))?
        .call_method0("exists")?
        .is_truthy()
}

fn signal_group(app: &Value, process: &Value, name: &str) -> PyResult<()> {
    Python::attach(|py| {
        let sig = app.bind(py).getattr("signal")?.getattr(name)?;
        match app
            .bind(py)
            .getattr("os")?
            .call_method1("killpg", (process.getattr(py, "pid")?, sig))
        {
            Err(e) if e.is_instance_of::<PyProcessLookupError>(py) => Ok(()),
            result => result.map(drop),
        }
    })
}

async fn finish_process(
    io: &Io,
    app: &Value,
    process: &Value,
    reader: Value,
    terminate: bool,
) -> PyResult<()> {
    if terminate {
        signal_group(app, process, "SIGTERM")?;
        // Оболочка могла выйти раньше утилиты, сохранившей открытый туннель.
        io.wait(|py| py.import("asyncio")?.call_method1("sleep", (0.25,)))
            .await?;
        signal_group(app, process, "SIGKILL")?;
        io.wait(|py| process.bind(py).call_method0("wait")).await?;
    }
    match io
        .wait(|py| py.import("asyncio")?.call_method1("wait_for", (reader, 3)))
        .await
    {
        Err(e) if Python::attach(|py| e.is_instance_of::<PyTimeoutError>(py)) => {
            signal_group(app, process, "SIGKILL")
        }
        result => result.map(drop),
    }
}

async fn inspect_disk(io: &Io, app: &Value, job: &Value) -> PyResult<String> {
    let output = io
        .wait(|py| {
            let app = app.bind(py);
            let job = job.bind(py);
            // Tracker меняется на цикле событий. Пулу передаём снимок параметров.
            let budget = (
                job.getattr("path")?,
                job.getattr("data")?,
                job.getattr("tracker")?.getattr("track")?,
                job.getattr("available")?,
            );
            py.import("asyncio")?.call_method1(
                "to_thread",
                (
                    app.getattr("core")?.getattr("worker_inspect_disk")?,
                    budget,
                    app.getattr("spool")?,
                    app.getattr("MAX_RESULTS")?,
                    app.getattr("archive_limits")?,
                    app.getattr("shutil")?.getattr("disk_usage")?,
                ),
            )
        })
        .await?;
    Python::attach(|py| {
        let (reason, free): (String, Option<u64>) = output.extract(py)?;
        if let Some(free) = free {
            job.bind(py)
                .getattr("status")?
                .set_item("disk_free", free)?;
        }
        Ok(reason)
    })
}

#[pyfunction]
fn worker_run_process(
    app: Value,
    job: Value,
    command: Value,
    env: Value,
    stream: Value,
    position: (usize, usize),
    sandbox: Value,
) -> Task {
    Task::new(move |io| async move {
        let process = io
            .wait(|py| {
                let app = app.bind(py);
                let path = job.bind(py).getattr("path")?;
                let args = worker_process_args(
                    &app.getattr("sys")?.getattr("executable")?,
                    sandbox.bind(py),
                    &path,
                    command.bind(py),
                )?;
                let sub = app.getattr("subprocess")?;
                py.import("asyncio")?
                    .getattr("create_subprocess_exec")?
                    .call(
                        pyo3::types::PyTuple::new(
                            py,
                            args.try_iter()?.collect::<PyResult<Vec<_>>>()?,
                        )?,
                        Some(
                            &obj!(py, "cwd"=>path.call_method1("joinpath", ("run",))?, "env"=>env,
                            "stdin"=>sub.getattr("DEVNULL")?, "stdout"=>sub.getattr("PIPE")?,
                            "stderr"=>sub.getattr("STDOUT")?, "start_new_session"=>true),
                        ),
                    )
            })
            .await?;
        let (index, count) = position;
        let (reader, mut schedule) = Python::attach(|py| -> PyResult<_> {
            let drain = job.bind(py).call_method1(
                "drain",
                (process.getattr(py, "stdout")?, stream, index, count),
            )?;
            let reader = py
                .import("asyncio")?
                .call_method1("create_task", (drain,))?;
            Ok((
                reader.unbind(),
                WorkerSchedule::new(
                    job.bind(py).getattr("start")?.extract()?,
                    app.bind(py).getattr("MAX_RUNTIME")?.extract()?,
                ),
            ))
        })?;
        let mut reason = String::new();
        let running = || {
            Python::attach(|py| {
                process
                    .getattr(py, "returncode")
                    .map(|code| code.is_none(py))
            })
        };
        let stopped = || Python::attach(|py| cancelled(&job.bind(py).getattr("path")?));
        let result = async {
            while running()? {
                io.wait(|py| py.import("asyncio")?.call_method1("sleep", (0.3,)))
                    .await?;
                let (state, inspect) = Python::attach(|py| {
                    let now = app.bind(py).getattr("time")?.getattr("monotonic")?;
                    poll_worker(
                        job.bind(py),
                        reader.bind(py),
                        index,
                        count,
                        &now,
                        &mut schedule,
                    )
                })?;
                reason = if inspect {
                    inspect_disk(&io, &app, &job).await?
                } else {
                    state.to_owned()
                };
                if !reason.is_empty() {
                    break;
                }
            }
            PyResult::Ok(())
        }
        .await;
        finish_process(
            &io,
            &app,
            &process,
            reader,
            running()? || !reason.is_empty() || stopped()?,
        )
        .await?;
        result?;
        if stopped()? {
            reason = "cancelled".to_owned();
        }
        Python::attach(|py| {
            Ok((process.getattr(py, "returncode")?, reason)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_drain_pipe, m)?)?;
    m.add_function(wrap_pyfunction!(worker_run_process, m)?)
}
