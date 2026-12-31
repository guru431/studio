//! Потоки файлов и архивов. Доступ проверяется после чтения каждого блока.
//! Закрываем источник и при отмене запроса, и при досрочном aclose потребителя.
use super::processing_uploads::discard;
use crate::{
    async_task::{Io, Task, Value},
    disk_resources::TransferBudget,
    media_persistence::media_archive_live,
    workbench_upload::media_upload_chunk,
    worker_operations::{workbench_deliver, workbench_destination},
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PySet};

async fn close(io: &Io, reader: Value) -> PyResult<()> {
    io.wait(|py| {
        py.import("asyncio")?
            .call_method1("to_thread", (reader.getattr(py, "close")?,))
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn media_checked_chunks(reader: Value, live: Value) -> Task {
    Task::new(move |io| async move {
        let result = async {
            loop {
                let block = io
                    .wait(|py| {
                        py.import("asyncio")?.call_method1(
                            "to_thread",
                            (
                                py.import("builtins")?.getattr("next")?,
                                &reader,
                                PyBytes::new(py, b""),
                            ),
                        )
                    })
                    .await?;
                if !Python::attach(|py| -> PyResult<_> {
                    Ok(block.is_truthy(py)? && live.bind(py).call0()?.is_truthy()?)
                })? {
                    break;
                }
                io.emit(block).await?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        close(&io, reader).await?;
        result
    })
}

#[pyfunction]
fn media_archive_chunks(
    reader: Value,
    iterate: Value,
    request: Value,
    uid: i64,
    selection: Option<(Value, Value)>,
) -> Task {
    Task::new(move |io| async move {
        let result = async {
            let items = Python::attach(|py| {
                iterate
                    .bind(py)
                    .call1((&reader,))?
                    .call_method0("__aiter__")
                    .map(Bound::unbind)
            })?;
            while let Some(item) = io.next(&items).await? {
                let block = Python::attach(|py| -> PyResult<_> {
                    let digest = request.bind(py).getattr("state")?.getattr("digest")?;
                    let check = py.import("lock_policy")?.getattr("stream_live")?;
                    if let Some((assets, held)) = &selection {
                        // Центральный каталог содержит имена всех выбранных файлов.
                        let (path, block): (Value, Value) = item.extract(py)?;
                        media_archive_live(
                            &digest,
                            uid,
                            path.bind(py),
                            assets.bind(py),
                            held.bind(py),
                            (
                                check,
                                py.import("protected_policy")?
                                    .getattr("any_protected_media")?,
                            ),
                            &py.import("media")?.getattr("StorageError")?,
                        )?;
                        Ok(Some(block))
                    } else {
                        let sections = PySet::new(py, ["media"])?;
                        Ok(check
                            .call1((digest, uid, sections))?
                            .is_truthy()?
                            .then_some(item))
                    }
                })?;
                let Some(block) = block else { break };
                io.emit(block).await?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        close(&io, reader).await?;
        result
    })
}

#[pyfunction]
fn workbench_copy_input(
    request: Value,
    stream: Value,
    path: Value,
    temp: Value,
    limit: i128,
    reserve: i128,
) -> Task {
    Task::new(move |io| copy_input(io, request, stream, path, temp, limit, reserve))
}

pub(crate) async fn copy_input(
    io: Io,
    request: Value,
    stream: Value,
    path: Value,
    temp: Value,
    limit: i128,
    reserve: i128,
) -> PyResult<Value> {
    let budget = Python::attach(|py| Py::new(py, TransferBudget::new(limit, reserve)))?;
    let source = Python::attach(|py| {
        request
            .bind(py)
            .call_method0("stream")?
            .call_method0("__aiter__")
            .map(Bound::unbind)
    })?;
    while let Some(chunk) = io.next(&source).await? {
        let present = Python::attach(|py| {
            let app = py.import("media_workbench")?;
            media_upload_chunk(
                budget.try_borrow_mut(py)?,
                chunk.bind(py),
                path.bind(py),
                temp.bind(py),
                &app.getattr("shutil")?.getattr("disk_usage")?,
                &app.getattr("HTTPException")?,
            )?;
            chunk.is_truthy(py)
        })?;
        if !present {
            continue;
        }
        io.wait(|py| {
            py.import("asyncio")?
                .call_method1("to_thread", (stream.getattr(py, "write")?, chunk))
        })
        .await?;
        Python::attach(|py| {
            let status = path.bind(py).call_method1("joinpath", ("status.json",))?;
            py.import("os")?
                .call_method1("utime", (status, py.None()))
                .map(|_| ())
        })?;
    }
    Python::attach(|py| budget.try_borrow(py)?.size.into_py_any(py))
}

#[pyfunction]
fn workbench_send_result(uid: i64, request: Value, body: Value, target: Value, raw: Value) -> Task {
    Task::new(move |io| send_result(io, uid, request, body, target, raw))
}

pub(crate) async fn send_result(
    io: Io,
    uid: i64,
    request: Value,
    body: Value,
    target: Value,
    raw: Value,
) -> PyResult<Value> {
    let (name, mime) = Python::attach(|py| {
        let app = py.import("media_workbench")?;
        py.import("operations")?.call_method1("check", (uid,))?;
        workbench_destination(
            uid,
            body.bind(py),
            raw.bind(py),
            (
                app.getattr("chat")?.getattr("_chat_row")?,
                app.getattr("chat_projects")?.getattr("access")?,
            ),
            &app.getattr("chat_project_files")?,
            &app.getattr("my_files")?,
            &app.getattr("transcribe_type")?,
        )
        .map(|(name, mime)| (name.unbind(), mime.unbind()))
    })?;
    let media = io
        .wait(|py| {
            let app = py.import("media_workbench")?;
            let chunks = app.call_method1("result_bytes", (target,))?;
            let limit = app.getattr("chat_project_files")?.getattr("UPLOAD_MAX")?;
            py.import("media")?
                .call_method1("save_stream", (uid, chunks, &mime, &name, limit))
        })
        .await?;
    let result = Python::attach(|py| {
        let app = py.import("media_workbench")?;
        py.import("auth")?.call_method1("recheck", (&request,))?;
        py.import("operations")?.call_method1("check", (uid,))?;
        let reply = workbench_deliver(
            &py.import("state")?.getattr("DB")?,
            uid.into_pyobject(py)?.as_any(),
            body.bind(py),
            (
                media.bind(py).clone(),
                name.into_bound(py),
                mime.into_bound(py),
            ),
            (
                app.getattr("chat")?.getattr("_chat_row")?,
                app.getattr("chat_projects")?.getattr("access")?,
                app.getattr("fail")?,
            ),
            &app.getattr("chat_project_files")?,
            (
                app.getattr("uuid")?.getattr("uuid4")?,
                py.import("clock")?.getattr("NOW")?,
            ),
        )?;
        reply.into_py_any(py)
    });
    if result.is_err() {
        discard(&io, uid, &media).await?;
    }
    result
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_checked_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_chunks, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_copy_input, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_send_result, m)?)
}
