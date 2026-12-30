//! Запись и удаление медиа. Транзакция завершается до первого ожидания.
//! Поток записи владеет путём до завершения последней операции со своим файлом.
use crate::{
    async_task::{Io, Task, Value},
    media_ledger::{media_detach, media_sweep},
    media_persistence::{media_begin_write, media_release_writer, media_track_writer},
    sqlite::{self, Obj},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

async fn shield(io: &Io, task: &Value, limit: &str) -> PyResult<Value> {
    io.wait(|py| {
        let aio = py.import("asyncio")?;
        aio.call_method1(
            "wait_for",
            (
                aio.call_method1("shield", (task,))?,
                py.import("media")?.getattr(limit)?,
            ),
        )
    })
    .await
}

// Не даём отмене прервать ожидание os.replace. Иначе очистка пройдёт до
// публикации файла. Таймаут будит внешний запрос, пока поток завершает шаг.
async fn step(
    io: &Io,
    stalled: &Value,
    start: impl for<'py> FnOnce(Python<'py>) -> PyResult<Obj<'py>>,
) -> PyResult<Value> {
    let task = Python::attach(|py| {
        py.import("asyncio")?
            .call_method1("ensure_future", (start(py)?,))
            .map(Bound::unbind)
    })?;
    let wait = async {
        let result = io
            .wait(|py| {
                let timeout = py.import("media")?.getattr("SAVE_TIMEOUT_SEC")?;
                py.import("asyncio")?.call_method(
                    "wait",
                    ((&task,),),
                    Some(&obj!(py,"timeout"=>timeout)),
                )
            })
            .await?;
        if !Python::attach(|py| result.bind(py).get_item(0)?.is_truthy())? {
            Python::attach(|py| -> PyResult<()> {
                if !stalled.bind(py).call_method0("done")?.is_truthy()? {
                    stalled.bind(py).call_method1("set_result", (py.None(),))?;
                }
                Ok(())
            })?;
            io.wait(|py| py.import("asyncio")?.call_method1("wait", ((&task,),)))
                .await?;
        }
        Ok::<_, PyErr>(())
    }
    .await;
    if let Err(e) = wait {
        if Python::attach(|py| -> PyResult<_> {
            Ok(e.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?))
        })? {
            io.wait(|py| py.import("asyncio")?.call_method1("wait", ((&task,),)))
                .await?;
        }
        return Err(e);
    }
    Python::attach(|py| task.call_method0(py, "result"))
}

#[pyfunction]
fn media_receive(full: Value, chunks: Value, limit: i128, stalled: Value, opener: Value) -> Task {
    Task::new(move |io| async move {
        let writer = Python::attach(|py| {
            py.import("media")?
                .getattr("core")?
                .call_method1("MediaStreamWriter", (full, limit))
                .map(Bound::unbind)
        })?;
        let writer = &writer;
        let simple = |name| {
            step(&io, &stalled, move |py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (writer.getattr(py, name)?,))
            })
        };
        let written = async {
            simple("prepare").await?;
            step(&io, &stalled, |py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (writer.getattr(py, "open")?, opener))
            })
            .await?;
            let items = Python::attach(|py| chunks.call_method0(py, "__aiter__"))?;
            while let Some(chunk) = io.next(&items).await? {
                step(&io, &stalled, |py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            writer.getattr(py, "write")?,
                            chunk,
                            py.import("media")?.getattr("TooBig")?,
                        ),
                    )
                })
                .await?;
            }
            simple("close").await?;
            step(&io, &stalled, |py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        writer.getattr(py, "publish")?,
                        py.import("os")?.getattr("replace")?,
                    ),
                )
            })
            .await
        }
        .await;
        if written.is_err() {
            simple("abort").await?;
        }
        written
    })
}

struct Write {
    uid: i64,
    id: Value,
    rel: Value,
    task: Value,
    stalled: Option<Value>,
}

impl Write {
    fn start(
        uid: i64,
        data: Value,
        mime: &Value,
        name: &Value,
        thumb: bool,
        limit: Option<i128>,
    ) -> PyResult<Self> {
        Python::attach(|py| {
            let media = py.import("media")?;
            let aio = py.import("asyncio")?;
            let saving = media.getattr("SAVING")?;
            let plan = media_begin_write(
                uid,
                mime.bind(py),
                &saving,
                &media.getattr("_plan")?,
                &media.getattr("queue")?,
            )?;
            let (id, rel): (Value, Value) = plan.extract()?;
            let launch = || -> PyResult<_> {
                let (job, stalled) = if let Some(maximum) = limit {
                    let stalled = aio
                        .call_method0("get_running_loop")?
                        .call_method0("create_future")?;
                    let target = py
                        .import("state")?
                        .getattr("CFG")?
                        .getattr("media_dir")?
                        .call_method1("joinpath", (&rel,))?;
                    (
                        media.call_method1("_stream", (target, data, maximum, &stalled))?,
                        Some(stalled.unbind()),
                    )
                } else {
                    (
                        aio.call_method(
                            "to_thread",
                            (media.getattr("write")?, uid, data, mime, name),
                            Some(&obj!(py,"thumb"=>thumb,"plan"=>plan)),
                        )?,
                        None,
                    )
                };
                Ok((aio.call_method1("ensure_future", (job,))?, stalled))
            };
            let (task, stalled) = match launch() {
                Ok(pair) => pair,
                Err(e) => {
                    saving.call_method1("discard", (&id,))?;
                    return Err(e);
                }
            };
            media_track_writer(&media.getattr("WRITERS")?, &task)?;
            Ok(Self {
                uid,
                id,
                rel,
                task: task.unbind(),
                stalled,
            })
        })
    }

    fn timeout(&self, py: Python<'_>) -> PyResult<PyErr> {
        let media = py.import("media")?;
        media.getattr("log")?.call_method1(
            "warning",
            (
                "media пользователя %d: хранилище не ответило за %d с",
                self.uid,
                media.getattr("SAVE_TIMEOUT_SEC")?,
            ),
        )?;
        Ok(PyErr::from_value(media.call_method1(
            "StorageError",
            (media.getattr("STALLED")?,),
        )?))
    }

    async fn wait(&self, io: &Io) -> PyResult<Value> {
        let Some(stalled) = self.stalled.as_ref() else {
            return match shield(io, &self.task, "SAVE_TIMEOUT_SEC").await {
                Err(e) if Python::attach(|py| e.is_instance_of::<PyTimeoutError>(py)) => {
                    Err(Python::attach(|py| self.timeout(py))?)
                }
                answer => answer,
            };
        };
        let waited = io
            .wait(|py| {
                let aio = py.import("asyncio")?;
                aio.call_method(
                    "wait",
                    ((&self.task, stalled),),
                    Some(&obj!(py,"return_when"=>aio.getattr("FIRST_COMPLETED")?)),
                )
            })
            .await;
        Python::attach(|py| {
            let task = self.task.bind(py);
            let result = waited.and_then(|_| {
                if task.call_method0("done")?.is_truthy()? {
                    task.call_method0("result").map(Bound::unbind)
                } else {
                    Err(self.timeout(py)?)
                }
            });
            task.call_method0("cancel")?;
            match result {
                Err(e) if e.is_instance_of::<PyOSError>(py) => Err(PyErr::from_value(
                    py.import("media")?
                        .call_method1("_storage_failed", (self.uid, e.value(py)))?,
                )),
                answer => answer,
            }
        })
    }

    async fn publish(self, io: Io, mime: Value, name: Value) -> PyResult<Value> {
        let result = self.wait(&io).await;
        Python::attach(|py| {
            media_release_writer(
                &py.import("media")?.getattr("SAVING")?,
                self.id.bind(py),
                self.task.bind(py),
            )
        })?;
        let written = result?;
        let inserted = Python::attach(|py| {
            let media = py.import("media")?;
            if self.stalled.is_some() {
                media.call_method1(
                    "_insert",
                    (&self.id, self.uid, &self.rel, mime, written, false, name),
                )?;
                Ok(self.id.clone_ref(py))
            } else {
                media.call_method1("insert", (written,)).map(Bound::unbind)
            }
        });
        if inserted.is_err() {
            io.wait(|py| {
                py.import("media")?
                    .call_method1("_purge", (PyList::new(py, [(&self.id, &self.rel)])?,))
            })
            .await?;
        }
        inserted
    }
}

#[pyfunction]
fn media_save_file(
    uid: i64,
    data: Value,
    mime: Value,
    name: Value,
    thumb: bool,
    limit: Option<i128>,
) -> Task {
    Task::new(move |io| async move {
        Write::start(uid, data, &mime, &name, thumb, limit)?
            .publish(io, mime, name)
            .await
    })
}

#[pyfunction]
fn media_delete_file(uid: Value, mid: Value, attempt: Value) -> Task {
    Task::new(move |io| async move {
        let task = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media")?;
            let db = py.import("state")?.getattr("DB")?;
            let rows = sqlite::write(&db, false, || {
                media_detach(
                    &db,
                    uid.bind(py),
                    mid.bind(py),
                    attempt.bind(py),
                    &app.getattr("referenced")?,
                    &py.import("clock")?.getattr("NOW")?,
                )
            })?;
            let Some(rows) = rows else { return Ok(None) };
            // Если предыдущее удаление зависло, путь дождётся прохода очереди.
            if app.getattr("REMOVING")?.is_truthy()? {
                return Ok(None);
            }
            let purge = app.call_method1("_purge", (rows,))?;
            Ok(Some(
                py.import("asyncio")?
                    .call_method1("ensure_future", (purge,))?
                    .unbind(),
            ))
        })?;
        if let Some(task) = task {
            if let Err(e) = shield(&io, &task, "DELETE_WAIT_SEC").await {
                Python::attach(|py| -> PyResult<()> {
                    if !e.is_instance_of::<PyTimeoutError>(py) {
                        return Err(e);
                    }
                    let app = py.import("media")?;
                    media_track_writer(&app.getattr("REMOVING")?, task.bind(py))?;
                    app.getattr("log")?.call_method1(
                        "warning",
                        (
                            "удаление файлов: хранилище не ответило за %d с — доудалит очередь",
                            app.getattr("DELETE_WAIT_SEC")?,
                        ),
                    )?;
                    Ok(())
                })?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn media_clean_orphans() -> Task {
    Task::new(move |io| async move {
        let rows = Python::attach(|py| -> PyResult<_> {
            let app = py.import("media")?;
            let db = py.import("state")?.getattr("DB")?;
            let (rows, unknown) = sqlite::write(&db, false, || {
                media_sweep(
                    &db,
                    py.import("db")?.getattr("VERSION")?.extract()?,
                    (
                        app.getattr("REFERENCES")?.cast_into()?,
                        app.getattr("NOT_REFERENCES")?.extract()?,
                    ),
                    app.getattr("_ORPHANS")?.extract()?,
                    &app.getattr("SAVING")?,
                    &py.import("clock")?.getattr("NOW")?,
                    (
                        app.getattr("ORPHAN_AGE_SEC")?.extract()?,
                        app.getattr("ORPHAN_BATCH")?.extract()?,
                    ),
                )
            })?;
            let log = app.getattr("log")?;
            let Some(rows) = rows else {
                log.call_method1(
                    "warning",
                    (
                        "чистка файлов: пропущена — в базе незнакомые ссылки на файлы (%d)",
                        unknown,
                    ),
                )?;
                return Ok(None);
            };
            if !rows.is_empty() {
                log.call_method1(
                    "info",
                    ("чистка файлов: без записи истории — %d", rows.len()),
                )?;
            }
            Ok(Some((rows.len(), rows.unbind())))
        })?;
        let Some((count, rows)) = rows else {
            return Ok(Python::attach(|py| py.None()));
        };
        if count > 0 {
            io.wait(|py| py.import("media")?.call_method1("_purge", (rows,)))
                .await?;
        }
        Python::attach(|py| count.into_py_any(py))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_receive, m)?)?;
    m.add_function(wrap_pyfunction!(media_save_file, m)?)?;
    m.add_function(wrap_pyfunction!(media_delete_file, m)?)?;
    m.add_function(wrap_pyfunction!(media_clean_orphans, m)?)
}
