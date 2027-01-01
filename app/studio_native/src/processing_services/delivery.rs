//! Публикация архивов, приём ответа с роликом и очередь удаления файлов.
use crate::{
    async_task::{Task, Value},
    media_ledger::{media_batch_paths, media_mark_removed},
    media_records::media_archive_create,
    media_requests::{media_archive_lookup, media_archive_plan, media_archive_request},
    video_transfer::{VideoTransfer, video_poll_action},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn media_create_archive(uid: Value, ids: Value) -> Task {
    Task::new(move |io| async move {
        let (ids, created) = Python::attach(|py| {
            let app = py.import("media")?;
            media_archive_request(
                ids.bind(py).cast()?,
                app.getattr("ARCHIVE_MAX")?.extract()?,
                app.getattr("ARCHIVES")?.cast()?,
                &app.getattr("clock")?.getattr("NOW")?,
                app.getattr("ARCHIVE_TTL_SEC")?.extract()?,
                &app.getattr("HTTPException")?,
            )
        })?;
        let rows = io
            .wait(|py| {
                py.import("media")?
                    .call_method1("_archive_ready", (&uid, ids))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("media")?;
            let token = app
                .getattr("secrets")?
                .call_method1("token_urlsafe", (18,))?;
            media_archive_create(
                app.getattr("ARCHIVES")?.cast()?,
                uid.bind(py),
                &token,
                rows.bind(py).cast()?,
                created,
                app.getattr("ARCHIVE_KEEP")?.extract()?,
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn media_open_selection(uid: i64, token: Value) -> Task {
    Task::new(move |io| async move {
        let held = Python::attach(|py| {
            let app = py.import("media")?;
            let now = app.getattr("clock")?.call_method0("NOW")?;
            media_archive_lookup(
                app.getattr("ARCHIVES")?.cast()?,
                uid.into_pyobject(py)?.as_any(),
                token.bind(py),
                now.extract()?,
                app.getattr("ARCHIVE_TTL_SEC")?.extract()?,
                &app.getattr("HTTPException")?,
                &app.getattr("GONE")?,
            )
            .map(Bound::unbind)
        })?;
        let rows = io
            .wait(|py| {
                py.import("media")?
                    .call_method1("_archive_ready", (uid, &held))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("media")?;
            app.getattr("log")?
                .call_method1("info", ("archive: %d файлов", rows.bind(py).len()?))?;
            let directory = py.import("state")?.getattr("CFG")?.getattr("media_dir")?;
            let (entries, assets, zone, headers) = media_archive_plan(
                rows.bind(py).cast()?,
                &directory,
                uid,
                &app.getattr("user_zone")?,
                &app.getattr("clock")?.getattr("NOW")?,
            )?;
            let blocks = app.call_method1("_zip_chunks", (entries, zone))?;
            (blocks, headers, (assets, held)).into_py_any(py)
        })
    })
}

#[pyfunction]
fn media_save_temporary(uid: i64, path: Value, mime: Value, name: Value, limit: u64) -> Task {
    Task::new(move |io| async move {
        let reader = Python::attach(|py| {
            py.import("media")?
                .getattr("core")?
                .call_method1("RecordingPlayback", (path,))
                .map(Bound::unbind)
        })?;
        let result = io
            .wait(|py| {
                let app = py.import("media")?;
                let operation = media_recording_chunks(reader.clone_ref(py));
                let chunks = app.call_method1("stream", (Py::new(py, operation)?,))?;
                app.call_method1("save_stream", (uid, chunks, mime, name, limit))
            })
            .await;
        // При отмене чтение в пуле должно завершиться до удаления файла.
        io.wait(|py| {
            py.import("async_file")?
                .call_method1("file_io", (reader.getattr(py, "close")?,))
        })
        .await?;
        result
    })
}

#[pyfunction]
fn media_close_pending() -> Task {
    Task::new(move |io| async move {
        let pending = Python::attach(|py| {
            let app = py.import("media")?;
            app.getattr("REMOVING")?
                .bitor(app.getattr("WRITERS")?)
                .map(Bound::unbind)
        })?;
        if Python::attach(|py| pending.is_truthy(py))? {
            io.wait(|py| {
                py.import("asyncio")?
                    .call_method("wait", (pending,), Some(&obj!(py, "timeout"=>5)))
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn media_archive_response(uid: i64, token: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let state = super::workers::nested(&io, media_open_selection(uid, token)).await?;
        Python::attach(|py| {
            let app = py.import("media")?;
            let (blocks, headers, selection): (Value, Value, Value) = state.extract(py)?;
            let operation = app.getattr("core")?.call_method1(
                "media_archive_chunks",
                (
                    blocks,
                    app.getattr("iterate_in_threadpool")?,
                    request,
                    uid,
                    selection,
                ),
            )?;
            let stream = app.call_method1("stream", (operation,))?;
            let args = obj!(py, "media_type"=>"application/zip", "headers"=>headers);
            app.call_method("StreamingResponse", (stream,), Some(&args))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn media_purge_paths(rows: Value) -> Task {
    Task::new(move |io| async move {
        let missed = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("media")?.getattr("remove_files")?, &rows),
                )
            })
            .await?;
        Python::attach(|py| {
            let count = media_mark_removed(
                &py.import("state")?.getattr("DB")?,
                rows.bind(py),
                missed.bind(py),
            )?;
            if count > 0 {
                py.import("media")?.getattr("log")?.call_method1(
                    "warning",
                    ("очередь удаления: не удалилось файлов — %d", count),
                )?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn media_purge_pending(uid: Value) -> Task {
    Task::new(move |io| async move {
        let rows = Python::attach(|py| {
            let saving = py.import("media")?.getattr("SAVING")?;
            media_batch_paths(&py.import("state")?.getattr("DB")?, uid.bind(py), &saving)
                .map(|rows| (!rows.is_empty()).then(|| rows.unbind()))
        })?;
        if let Some(rows) = rows {
            io.wait(|py| py.import("media")?.call_method1("_purge", (rows,)))
                .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn media_purge_loop() -> Task {
    Task::new(move |io| async move {
        loop {
            let pass = async {
                io.wait(|py| py.import("media")?.call_method0("purge"))
                    .await?;
                if Python::attach(|py| {
                    py.import("media")?.call_method0("orphans_due")?.is_truthy()
                })? {
                    io.wait(|py| py.import("media")?.call_method0("sweep_orphans"))
                        .await?;
                }
                PyResult::Ok(())
            }
            .await;
            if let Err(error) = pass {
                Python::attach(|py| {
                    if !error.is_instance_of::<PyException>(py) {
                        return Err(error);
                    }
                    py.import("media")?
                        .getattr("log")?
                        .call_method1(
                            "warning",
                            (
                                "очередь удаления: сбой прохода (%s)",
                                error.value(py).get_type().name()?,
                            ),
                        )
                        .map(drop)
                })?;
            }
            io.wait(|py| {
                py.import("clock")?
                    .call_method1("SLEEP", (py.import("media")?.getattr("PURGE_SEC")?,))
            })
            .await?;
        }
    })
}

#[pyfunction]
pub(super) fn video_receive_download(
    row: Value,
    conn: Value,
    name: Value,
    response: Value,
) -> Task {
    Task::new(move |io| async move {
        if !Python::attach(|py| response.bind(py).getattr("status_code")?.eq(200))? {
            io.wait(|py| response.bind(py).call_method0("aread"))
                .await?;
            let action = Python::attach(|py| {
                video_poll_action(
                    &py.import("state")?.getattr("DB")?,
                    row.bind(py),
                    conn.bind(py),
                    response.bind(py),
                    true,
                )
                .map(|action| action.map(Bound::unbind))
            })?;
            if let Some(action) = action {
                io.wait(|py| Ok(action.into_bound(py))).await?;
            }
            return Ok(Python::attach(|py| py.None()));
        }
        let (transfer, maximum) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("videos")?;
            let maximum = app.getattr("VIDEO_CONTENT_MAX")?.extract::<i128>()?;
            let transfer = Py::new(
                py,
                VideoTransfer::new(
                    row.bind(py).get_item("id")?.extract()?,
                    &response.bind(py).getattr("headers")?,
                    app.getattr("TRANSFERS")?.extract()?,
                    maximum,
                )?,
            )?;
            transfer.try_borrow(py)?.start(py)?;
            Ok((transfer, maximum))
        })?;
        let result = io
            .wait(|py| {
                let chunks = py.import("videos")?.call_method1(
                    "_limited",
                    (response.bind(py).call_method0("aiter_bytes")?, &transfer),
                )?;
                py.import("media")?.call_method(
                    "save_stream",
                    (row.bind(py).get_item("user_id")?, chunks, "video/mp4", name),
                    Some(&obj!(py, "max_bytes"=>maximum)),
                )
            })
            .await;
        Python::attach(|py| transfer.try_borrow(py)?.stop(py))?;
        result
    })
}

#[pyfunction]
fn media_recording_chunks(reader: Value) -> Task {
    Task::new(move |io| async move {
        loop {
            let next = io
                .wait(|py| {
                    py.import("asyncio")?
                        .call_method1("to_thread", (reader.getattr(py, "read")?,))
                })
                .await?;
            if !Python::attach(|py| next.is_truthy(py))? {
                return Ok(Python::attach(|py| py.None()));
            }
            io.emit(next).await?;
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_save_temporary, m)?)?;
    m.add_function(wrap_pyfunction!(media_close_pending, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_response, m)?)?;
    m.add_function(wrap_pyfunction!(media_create_archive, m)?)?;
    m.add_function(wrap_pyfunction!(media_open_selection, m)?)?;
    m.add_function(wrap_pyfunction!(media_purge_pending, m)?)?;
    m.add_function(wrap_pyfunction!(media_purge_paths, m)?)?;
    m.add_function(wrap_pyfunction!(media_purge_loop, m)?)?;
    m.add_function(wrap_pyfunction!(video_receive_download, m)?)?;
    m.add_function(wrap_pyfunction!(media_recording_chunks, m)?)
}
