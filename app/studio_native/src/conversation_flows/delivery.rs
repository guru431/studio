//! Порционная выдача без очереди между Rust и клиентом. Закрытие потребителя
//! в любой точке выдачи проходит через те же ветви уборки, что и ошибка чтения.
use super::Reply;
use crate::async_task::{Io, Task, Value};
use crate::chat_execution::log;
use crate::dialog_exports::ChatArchive;
use crate::project_transfers::{project_read_block, project_zip_live};
use crate::stream_round::stream_sse;
use crate::turn_controls::ChatFeed;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

#[pyfunction]
fn chat_events(task: Value, question: Value, digest: Value) -> Task {
    Task::new(move |io| async move {
        let start = Python::attach(|py| {
            let frame = obj!(py, "user_message_id"=>question,"assistant_message_id"=>task.getattr(py,"message_id")?);
            stream_sse("turn", &frame)?.into_py_any(py)
        })?;
        io.emit(start).await?;
        let mut feed = Python::attach(|py| -> PyResult<_> {
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            let interval = py.import("chat_limits")?.getattr("CHECK_SEC")?.extract()?;
            Ok(ChatFeed::new(now, interval))
        })?;
        loop {
            let pair = io
                .wait(|py| task.bind(py).getattr("queue")?.call_method0("get"))
                .await?;
            let (frame, finished) = Python::attach(|py| -> PyResult<_> {
                let pair = pair.bind(py);
                let now = py.import("clock")?.call_method0("NOW")?.extract()?;
                let open = py.import("chat_stream")?.getattr("_session_open")?;
                let result = feed.accept(
                    pair.get_item(0)?.extract()?,
                    &pair.get_item(1)?,
                    now,
                    digest.bind(py),
                    &open,
                )?;
                match result {
                    Some((frame, finished)) => Ok((frame.into_py_any(py)?, finished)),
                    None => {
                        log(
                            task.bind(py),
                            py.import("chat_limits")?.as_any(),
                            "чат %s: поток ответа %s закрыт — сессия",
                            None,
                        )?;
                        Ok((
                            stream_sse("closed", &PyDict::new(py))?.into_py_any(py)?,
                            true,
                        ))
                    }
                }
            })?;
            io.emit(frame).await?;
            if finished {
                return Ok(Python::attach(|py| py.None()));
            }
        }
    })
}

#[pyfunction]
fn project_staged_blocks(item: Value) -> Task {
    Task::new(move |io| async move {
        let file = Python::attach(|py| item.bind(py).get_item("file").map(Bound::unbind))?;
        io.wait(|py| {
            py.import("async_file")?
                .call_method1("file_io", (file.getattr(py, "seek")?, 0))
        })
        .await?;
        let hashes =
            Python::attach(|py| item.bind(py).get_item("hashes")?.extract::<Vec<Value>>())?;
        for digest in hashes {
            let block = io
                .wait(|py| {
                    let app = py.import("chat_project_files")?;
                    py.import("async_file")?.call_method1(
                        "file_io",
                        (
                            wrap_pyfunction!(project_read_block, py)?,
                            &file,
                            app.getattr("BLOCK")?,
                            digest,
                            app.getattr("_error")?,
                        ),
                    )
                })
                .await?;
            io.emit(block).await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
pub(super) fn project_zip_stream(
    uid: Value,
    pid: Value,
    request: Value,
    entries: Value,
    assets: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        let chunks = Python::attach(|py| {
            let media = py.import("media")?;
            let zone = media.call_method1("user_zone", (&uid,))?;
            media
                .call_method(
                    "_zip_chunks",
                    (entries, zone),
                    Some(&obj!(py,"strict"=>true)),
                )
                .map(Bound::unbind)
        })?;
        let result = async {
            let items = Python::attach(|py| {
                py.import("chat_project_files")?
                    .call_method1("iterate_in_threadpool", (&chunks,))?
                    .call_method0("__aiter__")
                    .map(Bound::unbind)
            })?;
            while let Some(item) = io.next(&items).await? {
                let block = Python::attach(|py| {
                    let app = py.import("chat_project_files")?;
                    let checks = (
                        py.import("chat_projects")?.getattr("access")?,
                        app.getattr("protected_media")?,
                    );
                    let digest = request.bind(py).getattr("state")?.getattr("digest")?;
                    let item = item.bind(py);
                    if !project_zip_live(
                        uid.bind(py),
                        pid.bind(py),
                        &digest,
                        assets.bind(py),
                        &item.get_item(0)?,
                        py.import("lock_policy")?.as_any(),
                        checks,
                    )? {
                        return Err(PyErr::from_value(py.import("media")?.call_method1(
                            "StorageError",
                            ("доступ к файлу архива изменился",),
                        )?));
                    }
                    Ok(item.get_item(1)?.unbind())
                })?;
                io.emit(block).await?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        io.wait(|py| {
            py.import("asyncio")?
                .call_method1("to_thread", (chunks.getattr(py, "close")?,))
        })
        .await?;
        result
    })
}

struct Archive {
    writer: ChatArchive,
    now: Value,
    uid: Value,
    live: Value,
}

impl Archive {
    fn new(
        py: Python<'_>,
        uid: Value,
        live: Value,
        text: &Value,
        local: &Py<PyList>,
    ) -> PyResult<Self> {
        let media = py.import("media")?;
        let zone = media.call_method1("user_zone", (&uid,))?;
        let out = media.call_method1("ZipWriter", (zone,))?;
        let now = py.import("clock")?.call_method0("NOW")?.unbind();
        let limit = py
            .import("chat_exports")?
            .getattr("ARCHIVE_MAX")?
            .extract()?;
        let writer = ChatArchive::new(
            out.unbind(),
            live.clone_ref(py),
            text.bind(py),
            local.bind(py),
            limit,
        )?;
        Ok(Self {
            writer,
            now,
            uid,
            live,
        })
    }

    async fn open(&self, io: &Io, source: Value, remote: bool) -> Reply {
        if remote {
            return io
                .wait(|py| {
                    let s = source.bind(py);
                    py.import("chat_exports")?.call_method1(
                        "_result",
                        (
                            &self.uid,
                            s.get_item(0)?,
                            s.get_item(1)?,
                            s.get_item(2)?,
                            s.get_item(3)?,
                            s.get_item(4)?,
                            &self.live,
                        ),
                    )
                })
                .await;
        }
        let result = io
            .wait(|py| {
                let dir = py.import("state")?.getattr("CFG")?.getattr("media_dir")?;
                let path = dir.call_method1("__truediv__", (source,))?;
                let file = py.import("async_file")?;
                let args = (
                    py.import("media")?.getattr("open_summed")?,
                    path,
                    py.import("takeout")?.getattr("CHUNK")?,
                );
                file.call_method(
                    "file_io",
                    args,
                    Some(&obj!(py,"dispose"=>file.getattr("discard_summed")?)),
                )
            })
            .await;
        match result {
            Err(err) if Python::attach(|py| err.is_instance_of::<PyFileNotFoundError>(py)) => {
                // Отсутствие одного файла допустимо, недоступность всего хранилища — ошибка.
                io.wait(|py| {
                    let dir = py.import("state")?.getattr("CFG")?.getattr("media_dir")?;
                    py.import("asyncio")?
                        .call_method1("to_thread", (dir.getattr("stat")?,))
                })
                .await?;
                Ok(Python::attach(|py| py.None()))
            }
            other => other,
        }
    }

    async fn send(
        &mut self,
        io: &Io,
        plain: &str,
        created: f64,
        opened: &Value,
        remote: bool,
    ) -> PyResult<bool> {
        let header = Python::attach(|py| {
            let data = opened.bind(py);
            let crc = data.get_item(1)?.extract()?;
            let size = data.get_item(2)?.extract()?;
            self.writer
                .entry(py, plain, created, crc, size, remote)
                .map(|h| h.map(Bound::unbind))
        })?;
        let Some(header) = header else {
            return Ok(false);
        };
        io.emit(header).await?;
        loop {
            let length = Python::attach(|py| {
                self.writer
                    .next_size(py, py.import("takeout")?.getattr("CHUNK")?.extract()?)
            })?;
            if length == 0 {
                return Ok(true);
            }
            let block = io
                .wait(|py| {
                    let read = opened.bind(py).get_item(0)?.getattr("read")?;
                    py.import("async_file")?
                        .call_method1("file_io", (read, length))
                })
                .await?;
            if !Python::attach(|py| self.writer.accept(block.bind(py)))? {
                return Ok(false);
            }
            io.emit(block).await?;
        }
    }

    async fn write(
        &mut self,
        io: &Io,
        text: Value,
        local: Py<PyList>,
        results: Py<PyList>,
    ) -> PyResult<bool> {
        let now = Python::attach(|py| self.now.bind(py).extract::<f64>())?;
        let header = Python::attach(|py| {
            self.writer
                .start(py, text.bind(py).extract()?, now)
                .map(|v| v.map(Bound::unbind))
        })?;
        let Some(header) = header else {
            return Ok(false);
        };
        io.emit(header).await?;
        if !Python::attach(|py| self.writer.active(py))? {
            return Ok(false);
        }
        io.emit(text).await?;
        loop {
            let item = Python::attach(|py| -> PyResult<_> {
                let ext = py.import("media")?.getattr("EXT")?;
                let item = self.writer.next_file(
                    local.bind(py),
                    results.bind(py),
                    self.now.bind(py),
                    &ext,
                )?;
                let Some((name, created, source, remote)) = item else {
                    return Ok(None);
                };
                Ok(Some((name, created.extract()?, source.unbind(), remote)))
            })?;
            let Some((name, created, source, remote)) = item else {
                break;
            };
            let opened = self.open(io, source, remote).await?;
            if Python::attach(|py| opened.is_none(py)) {
                self.writer.skip(name);
                continue;
            }
            let sent = self.send(io, &name, created, &opened, remote).await;
            io.wait(|py| {
                let close = opened.bind(py).get_item(0)?.getattr("close")?;
                py.import("async_file")?.call_method1("file_io", (close,))
            })
            .await?;
            if !sent? {
                return Ok(false);
            }
        }
        if !Python::attach(|py| self.writer.active(py))? {
            return Ok(false);
        }
        let report = Python::attach(|py| {
            self.writer
                .report(py, now)
                .map(|v| v.map(|(head, text)| (head.unbind(), text.into_any().unbind())))
        })?;
        if let Some((header, listed)) = report {
            io.emit(header).await?;
            if !Python::attach(|py| self.writer.active(py))? {
                return Ok(false);
            }
            io.emit(listed).await?;
        }
        let end = Python::attach(|py| self.writer.end(py).map(|v| v.map(Bound::unbind)))?;
        let Some(directory) = end else {
            return Ok(false);
        };
        io.emit(directory).await?;
        Ok(true)
    }
}

#[pyfunction]
pub(crate) fn chat_archive_stream(
    uid: Value,
    chat: Value,
    text: Value,
    local: Py<PyList>,
    results: Py<PyList>,
    mark: Value,
    live: Value,
) -> Task {
    Task::new(move |io| async move {
        let result = async {
            let mut archive =
                Python::attach(|py| Archive::new(py, uid.clone_ref(py), live, &text, &local))?;
            let complete = archive.write(&io, text, local, results).await?;
            Ok::<_, PyErr>((complete, archive.writer.written, archive.writer.absent()))
        }
        .await;
        Python::attach(|py| {
            py.import("takeout")?
                .call_method1("_release", (uid, mark))?;
            let logger = py.import("chat_exports")?.getattr("log")?;
            let prefix = chat.bind(py).get_item(PySlice::new(py, 0, 8, 1))?;
            match result {
                Ok((true, written, absent)) => {
                    logger.call_method1(
                        "info",
                        (
                            "chat archive %s: %d files, %d missing",
                            prefix,
                            written,
                            absent,
                        ),
                    )?;
                }
                Ok(_) => {}
                Err(err) if err.is_instance_of::<PyOSError>(py) => {
                    logger.call_method1(
                        "warning",
                        ("chat archive %s: storage broke off reading", prefix),
                    )?;
                    return Err(PyErr::from_value(
                        py.import("media")?
                            .call_method1("StorageError", ("хранилище оборвало чтение",))?,
                    ));
                }
                Err(err) => return Err(err),
            }
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_events, m)?)?;
    m.add_function(wrap_pyfunction!(project_staged_blocks, m)?)?;
    m.add_function(wrap_pyfunction!(project_zip_stream, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_stream, m)?)?;
    Ok(())
}
