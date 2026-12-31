//! Потоки файлов и событий. Читаем следующий блок только после запроса потребителя.
use crate::async_task::{Io, Task, Value};
use crate::cleaner_stream::CleanerEvents;
use crate::mcp_activity::mcp_media_size;
use crate::mcp_section_media::mcp_transcript_files;
use crate::owui_accounts::owui_file_live;
use crate::owui_delivery::OwuiFeed;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyConnectionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn cleaner_read_events(feed: Py<CleanerEvents>, response: Value, refused: Value) -> Task {
    Task::new(move |io| async move { forward_cleaner(&io, &feed, response, refused).await })
}

pub(crate) async fn forward_cleaner(
    io: &Io,
    feed: &Py<CleanerEvents>,
    response: Value,
    refused: Value,
) -> PyResult<Value> {
    let lines = Python::attach(|py| {
        if !response.bind(py).getattr("is_success")?.is_truthy()? {
            return Err(PyErr::from_value(
                refused
                    .bind(py)
                    .call1(("Не удалось прочитать ответ Cleaner", 502))?,
            ));
        }
        response
            .bind(py)
            .call_method0("aiter_lines")?
            .call_method0("__aiter__")
            .map(Bound::unbind)
    })?;
    while let Some(line) = io.next(&lines).await? {
        let item = Python::attach(|py| {
            let mut feed = feed.try_borrow_mut(py)?;
            match feed.feed(line.bind(py).cast()?) {
                Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
                    refused.bind(py).call1((e.value(py).str()?, 502))?,
                )),
                other => other?.map(|event| event.into_py_any(py)).transpose(),
            }
        })?;
        if let Some(item) = item {
            io.emit(item).await?;
        }
    }
    Python::attach(|py| {
        if !feed.try_borrow(py)?.done {
            return Err(PyErr::from_value(refused.bind(py).call1((
                "Cleaner оборвал ответ: сохранена полученная часть",
                502,
            ))?));
        }
        Ok(py.None())
    })
}

#[pyfunction]
pub(crate) fn owui_stream_file(
    response: Value,
    account: Value,
    request: Value,
    chunk: usize,
) -> Task {
    Task::new(move |io| async move {
        let blocks = Python::attach(|py| {
            let sizes = obj!(py, "chunk_size" => chunk);
            response
                .bind(py)
                .call_method("aiter_bytes", (), Some(&sizes))?
                .call_method0("__aiter__")
                .map(Bound::unbind)
        })?;
        while let Some(block) = io.next(&blocks).await? {
            let live = Python::attach(|py| {
                let digest = request.bind(py).getattr("state")?.getattr("digest")?;
                let db = py.import("state")?.getattr("DB")?;
                owui_file_live(
                    &db,
                    account.bind(py),
                    &digest,
                    &py.import("lock_policy")?.getattr("stream_live")?,
                )
            })?;
            if !live {
                return Err(PyConnectionError::new_err(
                    "Open WebUI file transfer interrupted",
                ));
            }
            io.emit(block).await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn owui_event_feed(
    q: Value,
    session: (Value, i64, i64),
    closed: (Value, String),
    watching: Value,
) -> Task {
    Task::new(move |io| async move {
        let mut feed = Python::attach(|py| {
            let app = py.import("owui")?;
            Ok::<_, PyErr>(OwuiFeed::new(
                app.getattr("clock")?.call_method0("NOW")?.extract()?,
                app.getattr("CHECK_SEC")?.extract()?,
            ))
        })?;
        loop {
            let reply = io
                .wait(|py| {
                    let app = py.import("owui")?;
                    app.getattr("asyncio")?.call_method1(
                        "wait_for",
                        (q.bind(py).call_method0("get")?, app.getattr("PING_SEC")?),
                    )
                })
                .await;
            let packet = Python::attach(|py| {
                let event = match reply {
                    Err(e) if e.is_instance_of::<PyTimeoutError>(py) => py.None(),
                    other => other?,
                };
                let now = py.import("clock")?.call_method0("NOW")?.extract()?;
                let stopped = (closed.0.bind(py).clone(), closed.1.clone());
                let session = (session.0.bind(py).clone(), session.1, session.2);
                feed.step(event.bind(py), now, stopped, session, watching.bind(py))
            })?;
            if let Some((frame, last)) = packet {
                io.emit(Python::attach(|py| frame.into_py_any(py))?).await?;
                if last {
                    return Ok(Python::attach(|py| py.None()));
                }
            }
        }
    })
}

/// На внешнем потоке проверяется верхняя граница. При сохранении в историю
/// дополнительно отклоняется пустой поток, включая поток пустых блоков.
#[pyfunction]
pub(crate) fn mcp_file_bytes(source: Value, maximum: Option<usize>) -> Task {
    Task::new(move |io| async move {
        let iter = Python::attach(|py| source.call_method0(py, "__aiter__"))?;
        let mut size = 0usize;
        loop {
            let next = io.next(&iter).await;
            let Some(chunk) = Python::attach(|py| match next {
                Err(e)
                    if maximum.is_some()
                        && e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)? =>
                {
                    Err(PyConnectionError::new_err(
                        "MCP artifact transfer was interrupted",
                    ))
                }
                other => other,
            })?
            else {
                break;
            };
            size = size.saturating_add(Python::attach(|py| chunk.bind(py).len())?);
            if maximum.is_some_and(|max| size > max) {
                return Err(PyConnectionError::new_err(
                    "MCP artifact exceeds the transfer limit",
                ));
            }
            io.emit(chunk).await?;
        }
        if maximum.is_none() && size == 0 {
            return Err(PyConnectionError::new_err("MCP artifact is empty"));
        }
        Ok(Python::attach(|py| py.None()))
    })
}

async fn save_part(
    io: &Io,
    session: &Value,
    part: (String, String, String),
    local: String,
    remaining: i64,
) -> PyResult<Option<Value>> {
    let (aid, mime, name) = part;
    let reply = io
        .wait(|py| {
            let sections = py.import("mcp_sections")?;
            let request = sections.call_method(
                "SimpleNamespace",
                (),
                Some(&obj!(py,"headers"=>PyDict::new(py))),
            )?;
            sections.call_method(
                "relay",
                (session, aid, &mime, request),
                Some(&obj!(py,"name"=>name)),
            )
        })
        .await?;
    if !Python::attach(|py| {
        reply
            .bind(py)
            .is_instance(&py.import("mcp_sections")?.getattr("ArtifactStream")?)
    })? {
        return Ok(None);
    }
    let result = async {
        if !Python::attach(|py| reply.bind(py).getattr("status_code")?.eq(200))? {
            return Ok(None);
        }
        io.wait(|py| {
            let stream = reply.bind(py).getattr("body_iterator")?;
            py.import("media")?.call_method1(
                "save_stream",
                (session.getattr(py, "uid")?, stream, mime, local, remaining),
            )
        })
        .await
        .map(Some)
    }
    .await;
    io.wait(|py| reply.bind(py).getattr("stack")?.call_method0("aclose"))
        .await?;
    result
}

#[pyfunction]
fn mcp_store_transcript(session: Value, result: Value, allowed: Value, srt: String) -> Task {
    Task::new(move |io| async move {
        let files =
            Python::attach(|py| mcp_transcript_files(result.bind(py), allowed.bind(py), &srt))?;
        let mut remaining = 32 << 20;
        for (part, local) in files {
            if remaining <= 0 {
                break;
            }
            let stored = save_part(&io, &session, part, local, remaining).await;
            let Some(mid) = Python::attach(|py| match stored {
                Err(e)
                    if e.is_instance_of::<PyConnectionError>(py)
                        || e.matches(
                            py,
                            &py.import("mcp_sections")?.getattr("HTTPException")?,
                        )?
                        || e.matches(py, &py.import("media")?.getattr("StorageError")?)? =>
                {
                    Ok(None)
                }
                other => other,
            })?
            else {
                continue;
            };
            remaining -= Python::attach(|py| {
                mcp_media_size(&py.import("state")?.getattr("DB")?, mid.bind(py))
            })?;
            io.emit(mid).await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_read_events, m)?)?;
    m.add_function(wrap_pyfunction!(owui_stream_file, m)?)?;
    m.add_function(wrap_pyfunction!(owui_event_feed, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_store_transcript, m)?)
}
