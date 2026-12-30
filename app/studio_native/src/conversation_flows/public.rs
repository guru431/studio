//! Публичные загрузки закрываются при отзыве ссылки, истечении пропуска
//! или появлении у файла связи с защищённым источником. Адрес не содержит
//! ни пропуска, ни имени файла.
use crate::async_task::{Task, Value};
use crate::chat_publication::chat_share_file;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

fn visitor<'py>(app: &Obj<'py>, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    app.call_method1("_visitor", (body.getattr("access")?,))
}

fn chunks(path: Value, size: u64, uid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let reader = Python::attach(|py| {
            py.import("media")?
                .call_method1("_read", (path, 0, size))
                .map(Bound::unbind)
        })?;
        let sent = async {
            loop {
                let block = io
                    .wait(|py| {
                        let next = py.import("builtins")?.getattr("next")?;
                        py.import("async_file")?
                            .call_method1("file_io", (next, &reader, PyBytes::new(py, b"")))
                    })
                    .await?;
                let eof = Python::attach(|py| -> PyResult<bool> {
                    let app = py.import("chat_shares")?;
                    visitor(&app, body.bind(py))?;
                    let file = body.getattr(py, "file")?;
                    if py
                        .import("protected_policy")?
                        .call_method1("media_is_protected", (&uid, file))?
                        .is_truthy()?
                    {
                        return Err(PyErr::from_value(app.call_method0("_refuse")?));
                    }
                    Ok(!block.is_truthy(py)?)
                })?;
                if eof {
                    break;
                }
                io.emit(block).await?;
            }
            Ok(Python::attach(|py| py.None()))
        }
        .await;
        io.wait(|py| {
            py.import("async_file")?
                .call_method1("file_io", (reader.getattr(py, "close")?,))
        })
        .await?;
        sent
    })
}

#[pyfunction]
fn chat_shared_download(body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (row, path, uid) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_shares")?;
            app.call_method1("_same_origin", (request,))?;
            let current = visitor(&app, body.bind(py))?;
            let (row, path) = chat_share_file(
                &py.import("state")?.getattr("DB")?,
                &current,
                &body.bind(py).getattr("file")?,
                py.import("media")?.as_any(),
                &py.import("protected_policy")?
                    .getattr("media_is_protected")?,
                &app.getattr("_refuse")?,
            )?;
            Ok((
                row.unbind(),
                path.unbind(),
                current.get_item("user_id")?.unbind(),
            ))
        })?;
        let stat = io
            .wait(|py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (path.getattr(py, "stat")?,))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("chat_shares")?;
            let size = match stat {
                Err(err) if err.is_instance_of::<PyFileNotFoundError>(py) => {
                    return Err(PyErr::from_value(app.call_method0("_refuse")?));
                }
                Err(err) if err.is_instance_of::<PyOSError>(py) => {
                    return Err(PyErr::from_value(app.call_method1(
                        "_refuse",
                        (503, "storage", "хранилище недоступно"),
                    )?));
                }
                other => other?.bind(py).getattr("st_size")?.extract::<u64>()?,
            };
            visitor(&app, body.bind(py))?;
            let name = row.bind(py).get_item("download_name")?;
            let headers = app.getattr("PUBLIC_HEADERS")?.cast::<PyDict>()?.copy()?;
            headers.set_item(
                "Content-Disposition",
                py.import("media")?.call_method1("disposition", (name,))?,
            )?;
            headers.set_item("Content-Length", size.to_string())?;
            headers.set_item("Content-Security-Policy", "default-src 'none'; sandbox")?;
            let data = py
                .import("studio_native")?
                .call_method1("stream", (chunks(path, size, uid, body),))?;
            let options = obj!(py,"headers"=>headers,"media_type"=>"application/octet-stream");
            app.call_method("StreamingResponse", (data,), Some(&options))
                .map(Bound::unbind)
        })
    })
}

// Для новой ссылки и обновления снимка одинаков порядок действий. Сравнение
// ожидаемой версии и итоговое шифрование остаются в chat_save_share.
#[pyfunction]
fn chat_publish_snapshot(request: Value, body: Value, chat: Value, refresh: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("chat_shares")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let options = obj!(py,"chat_id"=>&chat);
            let current = app.call_method("_owned", (&request,), Some(&options))?;
            if refresh && !current.is_truthy()? {
                app.call_method0("_gone")?;
            }
            let snapshot = app.call_method1(
                "regular_snapshot",
                (uid, chat, body.getattr(py, "reasoning")?),
            )?;
            options.set_item("refresh", refresh)?;
            app.call_method(
                "_store",
                (
                    request,
                    body,
                    snapshot.get_item(0)?,
                    current,
                    snapshot.get_item(1)?,
                ),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn chat_publish_item(request: Value, body: Value, kind: Value, id: Value, refresh: bool) -> Task {
    Task::new(move |io| async move {
        let (uid, current) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_shares")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            if refresh {
                app.call_method1("_shareable_row", (&kind, &uid, &id))?;
            }
            let options = obj!(py,"item_kind"=>&kind,"item_id"=>&id);
            let current = app.call_method("_owned", (&request,), Some(&options))?;
            if refresh && !current.is_truthy()? {
                app.call_method0("_gone")?;
            }
            Ok((uid.unbind(), current.unbind()))
        })?;
        let snapshot = io
            .wait(|py| {
                py.import("chat_shares")?.call_method1(
                    "item_snapshot",
                    (uid, &kind, &id, body.getattr(py, "source")?),
                )
            })
            .await?;
        io.wait(|py| {
            let data = snapshot.bind(py);
            let options = obj!(py,"item_kind"=>kind,"item_id"=>id,"refresh"=>refresh);
            py.import("chat_shares")?.call_method(
                "_store",
                (request, body, data.get_item(0)?, current, data.get_item(1)?),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn chat_publish_agent(
    request: Value,
    body: Value,
    agent: Value,
    project: Value,
    chat: Value,
    refresh: bool,
) -> Task {
    Task::new(move |io| async move {
        let (source, current) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_shares")?;
            let source = app
                .call_method1("_agent_source", (&request, &agent, &project, &chat))?
                .cast_into::<PyDict>()?;
            app.call_method1("_own_computer", (&request, &agent))?;
            let current = app.call_method("_owned", (&request,), Some(&source))?;
            if refresh && !current.is_truthy()? {
                app.call_method0("_gone")?;
            }
            source.set_item("refresh", refresh)?;
            Ok((source.unbind(), current.unbind()))
        })?;
        let snapshot = io
            .wait(|py| {
                let args = (&request, agent, project, chat, body.getattr(py, "title")?);
                py.import("chat_shares")?.call_method(
                    "agent_snapshot",
                    args,
                    Some(&obj!(py,"images"=>true)),
                )
            })
            .await?;
        io.wait(|py| {
            py.import("chat_shares")?.call_method(
                "_store",
                (request, body, snapshot, current),
                Some(source.bind(py)),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_shared_download, m)?)?;
    m.add_function(wrap_pyfunction!(chat_publish_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(chat_publish_item, m)?)?;
    m.add_function(wrap_pyfunction!(chat_publish_agent, m)?)?;
    Ok(())
}
