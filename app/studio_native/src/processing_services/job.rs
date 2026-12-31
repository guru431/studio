//! Один запуск медиазадания от чтения манифеста до публикации результатов.
//! Долгие операции с библиотекой остаются в пуле, состояние задания меняет только цикл событий.
use super::process::cancelled;
use crate::{
    async_task::{Io, Task, Value},
    media_retry::worker_disposition,
    worker_commands::WorkerCommands,
    worker_operations::{worker_doctor, worker_problem, worker_process_log},
    worker_runtime::{
        worker_edit_commands, worker_finish_job, worker_open_job, worker_path_env, worker_quota,
    },
};
use pyo3::exceptions::{PyKeyError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

const DOWNLOADER: &str = "/usr/local/bin/yt-dlp";

struct Job {
    app: Value,
    state: Value,
    path: Value,
    data: Value,
    broker: Option<Value>,
    archives: Py<PyDict>,
    failed: bool,
}

impl Job {
    async fn proxy(&mut self, io: &Io) -> PyResult<String> {
        let broker = self.broker.insert(
            io.wait(|py| {
                self.app
                    .bind(py)
                    .call_method1("proxy_socket", (&self.path,))
            })
            .await?,
        );
        Python::attach(|py| {
            let socket = broker.bind(py).getattr("sockets")?.get_item(0)?;
            let port: u16 = socket.call_method0("getsockname")?.get_item(1)?.extract()?;
            Ok(format!("http://127.0.0.1:{port}"))
        })
    }

    async fn downloader(&self, io: &Io, refresh: bool) -> PyResult<Value> {
        io.wait(|py| {
            let active = self
                .app
                .bind(py)
                .getattr("ytdlp_versions")?
                .getattr("active")?;
            let kwargs = PyDict::new(py);
            if refresh {
                kwargs.set_item("refresh", true)?;
            }
            py.import("asyncio")?
                .call_method("to_thread", (active, DOWNLOADER), Some(&kwargs))
        })
        .await
    }

    async fn prepare(&mut self, io: &Io, first: Value) -> PyResult<WorkerCommands> {
        let (kind, needs_service, needs_broker, home) = Python::attach(|py| -> PyResult<_> {
            let (kind, service, broker, home) =
                worker_open_job(&self.state.bind(py).getattr("data")?, self.data.bind(py))?;
            Ok((kind, service, broker, home.unbind()))
        })?;
        let proxy = if needs_broker {
            self.proxy(io).await?
        } else {
            String::new()
        };
        let env = Python::attach(|py| {
            let app = self.app.bind(py);
            worker_path_env(
                self.state.bind(py),
                app.getattr("BASE_ENV")?.cast()?,
                home.bind(py),
                &proxy,
                &app.getattr("spool")?.getattr("storage")?,
            )
            .map(Bound::unbind)
        })?;
        let entries = if matches!(kind.as_str(), "edit" | "download") {
            let entries = io
                .wait(|py| {
                    let read = self.app.bind(py).getattr("library")?.getattr("read")?;
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            read,
                            self.path.getattr(py, "parent")?,
                            self.data.bind(py).get_item("owner")?,
                        ),
                    )
                })
                .await?;
            Python::attach(|py| {
                worker_quota(
                    self.state.bind(py),
                    entries.bind(py),
                    &self.app.bind(py).getattr("library")?,
                )
            })?;
            Some(entries)
        } else {
            None
        };
        io.wait(|py| {
            py.import("asyncio")?.call_method1(
                "to_thread",
                (
                    self.app.getattr(py, "prepare_sources")?,
                    &self.path,
                    &self.data,
                ),
            )
        })
        .await?;
        let mut binary = Python::attach(|py| py.None());
        let (commands, extra): (Value, Py<PyDict>) = if kind == "download" {
            binary = self.downloader(io, false).await?;
            let plan = Python::attach(|py| {
                self.app.bind(py).call_method("download_plan", (&self.path, self.data.bind(py).get_item("download")?, proxy),
                    Some(&obj!(py, "available"=>self.state.getattr(py, "available")?, "ytdlp_bin"=>&binary)))?.extract()
            })?;
            let archives = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            self.app.getattr(py, "download_archives")?,
                            &self.path,
                            &self.data,
                            entries,
                        ),
                    )
                })
                .await?;
            self.archives = Python::attach(|py| {
                archives
                    .into_bound(py)
                    .cast_into::<PyDict>()
                    .map(Bound::unbind)
                    .map_err(PyErr::from)
            })?;
            plan
        } else if kind.ends_with("edit") {
            let services = if needs_service {
                io.wait(|py| {
                    let key = self
                        .broker
                        .as_ref()
                        .ok_or_else(|| PyValueError::new_err("missing broker"))?
                        .getattr(py, "service_key")?;
                    self.app
                        .bind(py)
                        .call_method1("job_services", (&self.path, proxy, key))
                })
                .await?
            } else {
                Python::attach(|py| PyDict::new(py).into_any().unbind())
            };
            Python::attach(|py| {
                worker_edit_commands(
                    self.state.bind(py),
                    &self.data.bind(py).get_item("edit")?,
                    services.bind(py).cast()?,
                    &self.app.bind(py).getattr("edit_plan")?,
                    first.bind(py),
                )?
                .extract()
            })?
        } else {
            Python::attach(|py| -> PyResult<_> {
                let app = self.app.bind(py);
                let (commands, extra) =
                    worker_doctor(&app.getattr("TOOLS")?, app.getattr("YTDLP")?.extract()?)?;
                Ok((commands.into_any().unbind(), extra.unbind()))
            })?
        };
        Python::attach(|py| {
            WorkerCommands::new(
                self.data.clone_ref(py),
                kind,
                commands.bind(py),
                env,
                extra,
                self.archives.clone_ref(py),
                binary,
            )
        })
    }

    async fn run(&self, io: &Io, sequence: &mut WorkerCommands, stream: Value) -> PyResult<()> {
        loop {
            let command = Python::attach(|py| -> PyResult<_> {
                let job = self.state.bind(py);
                let Some((command, env, index, count)) = sequence.current(job)? else {
                    return Ok(None);
                };
                Ok(Some(
                    job.call_method1("run", (command, env, &stream, index, count))?
                        .unbind(),
                ))
            })?;
            let Some(command) = command else {
                return Ok(());
            };
            let result = io.wait(|py| Ok(command.into_bound(py))).await?;
            let (code, reason): (Value, String) = Python::attach(|py| result.extract(py))?;
            if Python::attach(|py| sequence.completed(self.state.bind(py), code.bind(py), &reason))?
            {
                let updated = self.downloader(io, true).await?;
                Python::attach(|py| {
                    sequence.refreshed(
                        self.state.bind(py),
                        updated.bind(py),
                        code.bind(py),
                        &reason,
                    )
                })?;
            }
        }
    }

    async fn execute(&mut self, io: &Io, first: Value) -> PyResult<String> {
        let mut sequence = self.prepare(io, first).await?;
        let stream =
            Python::attach(|py| worker_process_log(self.path.bind(py)).map(Bound::unbind))?;
        let result = self
            .run(io, &mut sequence, Python::attach(|py| stream.clone_ref(py)))
            .await;
        self.failed = sequence.failed;
        Python::attach(|py| stream.call_method0(py, "close"))?;
        result?;
        Ok(sequence.reason)
    }

    fn problem(&mut self, error: PyErr) -> PyResult<String> {
        Python::attach(|py| {
            let app = self.app.bind(py);
            let full = app.getattr("library")?.getattr("Full")?;
            if !(error.is_instance(py, &full)
                || error.is_instance_of::<PyKeyError>(py)
                || error.is_instance_of::<PyOSError>(py)
                || error.is_instance_of::<PyValueError>(py)
                || error.is_instance(py, &app.getattr("subprocess")?.getattr("SubprocessError")?))
            {
                return Err(error);
            }
            let (failed, reason) = worker_problem(
                error.value(py),
                self.failed,
                &full,
                &app.getattr("spool")?.getattr("SPACE_ERRORS")?,
            )?;
            self.failed = failed;
            Ok(reason.to_owned())
        })
    }

    async fn cleanup(&mut self, io: &Io) -> PyResult<()> {
        if let Some(broker) = self.broker.take() {
            io.wait(|py| {
                let broker = broker.bind(py);
                broker.call_method0("close")?;
                if broker.hasattr("tunnels")? {
                    for task in broker.getattr("tunnels")?.try_iter()? {
                        task?.call_method0("cancel")?;
                    }
                }
                broker.call_method0("wait_closed")
            })
            .await?;
        }
        Python::attach(|py| {
            self.state.call_method0(py, "save")?;
            self.app
                .call_method1(py, "cleanup", (&self.path, self.state.getattr(py, "data")?))?;
            Ok(())
        })
    }

    async fn publish(self, io: &Io, reason: String) -> PyResult<Value> {
        let result = io
            .wait(|py| {
                let app = self.app.bind(py);
                let status = self.state.bind(py).getattr("status")?;
                let (reason, keep) = worker_disposition(
                    &reason,
                    status.cast()?,
                    cancelled(self.path.bind(py))?,
                    self.failed,
                    self.data.bind(py).get_item("kind")?.eq("download")?,
                )?;
                let files = (
                    app.getattr("output_paths")?,
                    app.getattr("partial_files")?,
                    app.getattr("spool")?.getattr("OUTPUT_MAX")?,
                );
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        app.getattr("core")?.getattr("worker_collect")?,
                        &self.state,
                        self.data,
                        (self.failed, reason, keep),
                        self.archives,
                        app.getattr("library")?,
                        files,
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = self.app.bind(py);
            let result = result.bind(py);
            worker_finish_job(
                self.state.bind(py),
                result.get_item(0)?.cast()?,
                self.failed,
                result.get_item(1)?.extract()?,
                &app.getattr("spool")?,
                &app.getattr("shutil")?.getattr("rmtree")?,
                &app.getattr("time")?.getattr("time")?,
            )?;
            Ok(py.None())
        })
    }
}

#[pyfunction]
fn worker_run_job(app: Value, state: Value, data: Value, first: Value) -> Task {
    Task::new(move |io| async move {
        let mut job = Python::attach(|py| -> PyResult<_> {
            state.call_method0(py, "save")?;
            Ok(Job {
                app,
                path: state.getattr(py, "path")?,
                state,
                data,
                broker: None,
                archives: PyDict::new(py).unbind(),
                failed: false,
            })
        })?;
        let result = job.execute(&io, first).await.or_else(|e| job.problem(e));
        job.cleanup(&io).await?;
        job.publish(&io, result?).await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_run_job, m)?)
}
