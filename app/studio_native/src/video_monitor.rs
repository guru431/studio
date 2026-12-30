//! Опрос шлюза и передача роликов. У каждого подключения последовательный
//! проход. Сбой сети ставит на паузу только это подключение.
use super::{end_binding, prefix};
use crate::{
    async_task::{Io, Task, Value},
    sqlite::Obj,
    video_flow::video_stop_record,
    video_jobs::video_fetch_failure,
    video_transfer::{VideoTransfer, video_pause_connection, video_poll_action},
};
use pyo3::exceptions::{PyException, PyOSError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn video_stop_item(uid: i64, id: Value, trash: bool) -> Task {
    Task::new(move |io| async move {
        let remote = || {
            Python::attach(|py| {
                py.import("videos")?
                    .call_method("_mcp_video", (uid, &id), Some(&obj!(py,"job"=>!trash)))
                    .map(Bound::unbind)
            })
        };
        let item = remote()?;
        if !Python::attach(|py| item.is_none(py)) {
            io.wait(|py| {
                py.import("mcp_sections")?.call_method1(
                    "cancel_gallery",
                    (uid, "video", item.bind(py).get_item("mcp_job_id")?),
                )
            })
            .await?;
            // За время отмены задача могла исчезнуть или сменить источник.
            let current = remote()?;
            return Python::attach(|py| {
                if !trash {
                    return py
                        .import("videos")?
                        .call_method1("_mcp_video_out", (current,))
                        .map(Bound::unbind);
                }
                if !current.is_none(py) {
                    let source = current.bind(py).get_item("source_media_id")?;
                    py.import("mcp_sections")?.call_method(
                        "trash_gallery",
                        (&current, "video"),
                        Some(&obj!(py,"source_id"=>source)),
                    )?;
                }
                Ok(py.None())
            });
        }
        let (row, active) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("videos")?;
            let row = app.call_method1("_row", (uid, &id))?;
            let active = app.getattr("ACTIVE")?.contains(row.get_item("state")?)?;
            Ok((row.unbind(), active))
        })?;
        let words = if active {
            io.wait(|py| py.import("videos")?.call_method1("_drop", (row,)))
                .await?
        } else {
            Python::attach(|py| py.None())
        };
        Python::attach(|py| {
            let app = py.import("videos")?;
            if active || trash {
                let changed = video_stop_record(
                    &py.import("state")?.getattr("DB")?,
                    uid,
                    id.bind(py),
                    words.bind(py),
                    trash,
                )?;
                if changed || trash {
                    let label = if trash {
                        "ролик %s: в корзине"
                    } else {
                        "ролик %s: отменён"
                    };
                    app.getattr("log")?
                        .call_method1("info", (label, prefix(id.bind(py))?))?;
                }
            }
            if trash {
                return Ok(py.None());
            }
            app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn video_stream_bytes(chunks: Value, transfer: Py<VideoTransfer>) -> Task {
    Task::new(move |io| async move {
        let items = Python::attach(|py| chunks.call_method0(py, "__aiter__"))?;
        while let Some(block) = io.next(&items).await? {
            Python::attach(|py| transfer.try_borrow_mut(py)?.accept(block.bind(py)))?;
            io.emit(block).await?;
        }
        Python::attach(|py| {
            transfer.try_borrow(py)?.finish(py)?;
            Ok(py.None())
        })
    })
}

async fn drop_remote(io: &Io, row: &Value, conn: &Value) -> PyResult<()> {
    io.wait(|py| {
        let row = row.bind(py);
        py.import("videos")?.call_method1(
            "_drop_quietly",
            (conn, row.get_item("gateway_id")?, row.get_item("id")?),
        )
    })
    .await?;
    Ok(())
}

async fn advance(io: &Io, row: &Value, conn: &Value, mid: Value) -> PyResult<()> {
    let next = io
        .wait(|py| {
            py.import("videos")?
                .call_method1("_advance", (row, conn, mid))
        })
        .await;
    if let Err(e) = next {
        let known = Python::attach(|py| -> PyResult<_> {
            Ok(e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance(py, &py.import("videos")?.getattr("HTTPException")?)
                || e.is_instance(py, &py.import("audio")?.getattr("AudioError")?)
                || e.is_instance(py, &py.import("media")?.getattr("StorageError")?))
        })?;
        if !known {
            return Err(e);
        }
        io.wait(|py| {
            py.import("videos")?
                .call_method1("_fail", (row, "Не удалось продолжить ролик"))
        })
        .await?;
    }
    Ok(())
}

async fn complete(io: &Io, row: &Value, conn: &Value, mid: Value) -> PyResult<()> {
    if Python::attach(|py| row.bind(py).get_item("sequence_seconds")?.is_truthy())? {
        let result = advance(io, row, conn, mid).await;
        drop_remote(io, row, conn).await?;
        return result;
    }
    // Сначала публикуем результат. Отказ при последующем удалении задания
    // со шлюза уже не мешает пользователю получить скачанный файл.
    let published = Python::attach(|py| -> PyResult<_> {
        let id = row.bind(py).get_item("id")?;
        let app = py.import("videos")?;
        let published = app
            .call_method1("_settle", (&id, "done", "готово", &mid))?
            .is_truthy()?;
        if published {
            app.getattr("log")?
                .call_method1("info", ("ролик %s: готов, в истории", prefix(&id)?))?;
        }
        Ok(published)
    })?;
    if !published {
        io.wait(|py| {
            py.import("videos")?
                .call_method1("_forget", (row.bind(py).get_item("user_id")?, mid))
        })
        .await?;
    }
    drop_remote(io, row, conn).await
}

#[pyfunction]
fn video_fetch_content(row: Value, conn: Value, seed: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let label = if seed.is_none(py) {
                    row.bind(py).get_item("gateway_id")?
                } else {
                    seed.into_bound(py)
                };
                py.import("videos")?.call_method1(
                    "_download",
                    (&row, &conn, format!("studio-video-{label}.mp4")),
                )
            })
            .await;
        match result {
            Ok(mid) if !Python::attach(|py| mid.is_none(py)) => {
                complete(&io, &row, &conn, mid).await?
            }
            Ok(_) => {}
            Err(e) => {
                let (action, detail) = Python::attach(|py| {
                    let app = py.import("videos")?;
                    if !(e.is_instance_of::<PyTimeoutError>(py)
                        || e.is_instance(py, &app.getattr("TooBig")?)
                        || e.is_instance(py, &app.getattr("EmptyContent")?)
                        || e.is_instance(py, &app.getattr("HTTPException")?)
                        || e.is_instance(py, &py.import("media")?.getattr("StorageError")?)
                        || e.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?)
                        || e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?))
                    {
                        return Err(e);
                    }
                    video_fetch_failure(
                        &py.import("state")?.getattr("DB")?,
                        row.bind(py),
                        conn.bind(py),
                        e.value(py),
                    )
                    .map(|(action, detail)| (action, detail.map(Bound::unbind)))
                })?;
                match action {
                    "fail" | "reject" => {
                        io.wait(|py| {
                            py.import("videos")?.call_method1(
                                "_fail",
                                (&row, detail, (action == "reject").then_some(&conn)),
                            )
                        })
                        .await?;
                    }
                    "drop" => drop_remote(&io, &row, &conn).await?,
                    _ => {}
                }
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

async fn poll(io: &Io, row: &Value) -> PyResult<()> {
    let (conn, gateway) = Python::attach(|py| -> PyResult<_> {
        py.import("operations")?
            .call_method1("check", (row.bind(py).get_item("user_id")?,))?;
        let conn = py.import("videos")?.call_method1("_connection", (row,))?;
        Ok((conn.unbind(), row.bind(py).get_item("gateway_id")?.unbind()))
    })?;
    if Python::attach(|py| conn.is_none(py)) {
        io.wait(|py| {
            py.import("videos")?
                .call_method1("_fail", (row, "подключение шлюза удалено из профиля"))
        })
        .await?;
        return Ok(());
    }
    if Python::attach(|py| gateway.is_none(py)) {
        io.wait(|py| py.import("videos")?.call_method1("_resume", (row, conn)))
            .await?;
        return Ok(());
    }
    let reply = io
        .wait(|py| {
            let app = py.import("videos")?;
            let url = app.call_method1("_url", (&conn, gateway))?;
            py.import("upstream")?.call_method(
                "request",
                (&conn, "GET", url),
                Some(&obj!(py,"timeout"=>app.getattr("VIDEO_TIMEOUT_SEC")?)),
            )
        })
        .await;
    let action = Python::attach(|py| -> PyResult<_> {
        let row = row.bind(py);
        let conn = conn.bind(py);
        let upstream = py.import("upstream")?;
        let action = match reply {
            Ok(reply) => video_poll_action(
                &py.import("state")?.getattr("DB")?,
                row,
                conn,
                reply.bind(py),
                false,
            )?,
            Err(e) if e.is_instance(py, &upstream.getattr("UpstreamRefused")?) => {
                let words = upstream.call_method1("refused_words", (e.value(py), conn))?;
                Some(py.import("videos")?.call_method1("_fail", (row, words))?)
            }
            Err(e) if e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?) => {
                video_pause_connection(row, conn, e.value(py))?;
                None
            }
            Err(e) => return Err(e),
        };
        Ok(action.map(Bound::unbind))
    })?;
    if let Some(action) = action {
        io.wait(|py| Ok(action.into_bound(py))).await?;
    }
    Ok(())
}

fn warn(py: Python<'_>, row: Option<&Obj<'_>>, e: PyErr) -> PyResult<()> {
    if !e.is_instance_of::<PyException>(py) {
        return Err(e);
    }
    let log = py.import("videos")?.getattr("log")?;
    let name = e.get_type(py).name()?;
    if let Some(row) = row {
        log.call_method1(
            "warning",
            (
                "ролик %s: сбой прохода (%s)",
                prefix(&row.get_item("id")?)?,
                name,
            ),
        )?;
    } else {
        log.call_method1("warning", ("наблюдатель роликов: сбой прохода (%s)", name))?;
    }
    Ok(())
}

#[pyfunction]
fn video_poll_rows(rows: Vec<Value>) -> Task {
    Task::new(move |io| async move {
        for row in rows {
            let paused = Python::attach(|py| {
                let id = row.bind(py).get_item("connection_id")?;
                let deadline = py
                    .import("videos")?
                    .getattr("PAUSED")?
                    .call_method1("get", (id, 0))?;
                deadline.gt(py.import("clock")?.call_method0("NOW")?)
            })?;
            if paused {
                break;
            }
            let result = async {
                let binding = Python::attach(|py| -> PyResult<_> {
                    let guard = py
                        .import("operations")?
                        .call_method1("bind", (row.bind(py).get_item("user_id")?,))?;
                    guard.call_method0("__enter__")?;
                    Ok(guard.unbind())
                })?;
                let result = poll(&io, &row).await;
                end_binding(&binding)?;
                result
            }
            .await;
            if let Err(e) = result {
                Python::attach(|py| warn(py, Some(row.bind(py)), e))?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn video_watch_loop() -> Task {
    Task::new(move |io| async move {
        let result = async {
            loop {
                Python::attach(|py| match py.import("videos")?.call_method0("start_pass") {
                    Ok(_) => Ok(()),
                    Err(e) => warn(py, None, e),
                })?;
                io.wait(|py| {
                    py.import("clock")?
                        .call_method1("SLEEP", (py.import("videos")?.getattr("POLL_SEC")?,))
                })
                .await?;
            }
        }
        .await;
        io.wait(|py| {
            let active = py.import("videos")?.getattr("WATCHING")?;
            let tasks = PyTuple::new(py, active.cast::<PyDict>()?.values().iter())?;
            for task in tasks.iter() {
                task.call_method0("cancel")?;
            }
            py.import("asyncio")?.call_method(
                "gather",
                tasks,
                Some(&obj!(py,"return_exceptions"=>true)),
            )
        })
        .await?;
        result
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(video_stop_item, m)?)?;
    m.add_function(wrap_pyfunction!(video_stream_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(video_fetch_content, m)?)?;
    m.add_function(wrap_pyfunction!(video_poll_rows, m)?)?;
    m.add_function(wrap_pyfunction!(video_watch_loop, m)?)
}
