//! Передача файлов MCP с повторной проверкой прав и сохранение результатов в проекте.
use crate::async_task::{Io, Task, Value};
use crate::dialog_rules::mcp_upload_start;
use crate::mcp_activity::{mcp_add_media, mcp_trash_media};
use crate::mcp_file_bridge::mcp_copy_title;
use crate::mcp_file_queue::{
    McpResultCopies, mcp_media_budget, mcp_media_fields, mcp_publish_copy,
};
use crate::mcp_pipeline::mcp_upload_payload;
use crate::mcp_transfer_policy::{McpChunkTransfer, mcp_allow_files, mcp_chunk_fallback};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyConnectionError, PyException, PyOSError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn mcp_send_artifact(
    session: Value,
    data: Value,
    mime: Value,
    name: Value,
    checks: (Value, Value, Value),
) -> Task {
    Task::new(move |io| async move {
        let (transfer, allow_transfer, allow_upload) = checks;
        let reply = io
            .wait(|py| {
                let app = py.import("mcp_sections")?;
                let (args, extra) =
                    mcp_upload_payload(data.bind(py), mime.bind(py), name.bind(py))?;
                let timeout = app
                    .getattr("mcp")?
                    .getattr("TIMEOUT")?
                    .extract::<usize>()?
                    .saturating_add(extra);
                let options = obj!(py, "timeout" => timeout, "allow" => allow_upload);
                app.call_method("call", (&session, "artifact_upload", args), Some(&options))
            })
            .await;
        // На время передачи блоками не удерживаем исходный запрос с Base64 и его traceback.
        let name = match reply {
            Ok(reply) => {
                return Python::attach(|py| {
                    py.import("mcp_sections")?
                        .call_method1("uploaded_artifact", (reply,))
                        .map(Bound::unbind)
                });
            }
            Err(e) => Python::attach(|py| {
                let app = py.import("mcp_sections")?;
                if !e.matches(py, &app.getattr("HTTPException")?)? {
                    return Err(e);
                }
                mcp_chunk_fallback(
                    e.value(py).as_any(),
                    transfer.bind(py),
                    allow_transfer.bind(py),
                    name.bind(py),
                    app.getattr("ARTIFACT_PREPARE_UPLOAD")?.extract()?,
                    &app.getattr("mcp")?.getattr("refused")?,
                )?
                .into_py_any(py)
            })?,
        };
        let plan = io
            .wait(|py| {
                let app = py.import("mcp_sections")?;
                let args = mcp_upload_start(
                    &data.bind(py).len()?.into_bound_py_any(py)?,
                    mime.bind(py),
                    name.bind(py),
                )?;
                let options = obj!(py, "allow" => &allow_transfer);
                app.call_method(
                    "call",
                    (&session, app.getattr("ARTIFACT_PREPARE_UPLOAD")?, args),
                    Some(&options),
                )
            })
            .await?;
        let mut chunks = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let mcp = app.getattr("mcp")?;
            let checks = (
                app.getattr("uploaded_artifact")?,
                allow_transfer.into_bound(py),
                mcp.getattr("refused")?,
            );
            McpChunkTransfer::new(
                plan.bind(py),
                data.bind(py),
                app.getattr("ARTIFACT_UPLOAD_CHUNK")?.extract()?,
                mcp.getattr("TIMEOUT")?.extract()?,
                checks,
            )
        })?;
        loop {
            let response = io
                .wait(|py| {
                    let (method, path, payload) = chunks.request(py)?;
                    py.import("mcp_contracts")?.call_method(
                        "call",
                        (&session, method, path),
                        Some(&payload),
                    )
                })
                .await?;
            let done = Python::attach(|py| {
                let (code, part) = response.bind(py).extract()?;
                let failed = py.import("mcp_contracts")?.getattr("_failed")?;
                chunks
                    .accept(code, &part, &failed)?
                    .map(|reply| {
                        py.import("mcp_sections")?
                            .call_method1("uploaded_artifact", (reply,))
                            .map(Bound::unbind)
                    })
                    .transpose()
            })?;
            if let Some(done) = done {
                return Ok(done);
            }
        }
    })
}

async fn keep_one(
    io: &Io,
    task: &Value,
    server: &Value,
    step: &Value,
    entry: &Value,
) -> PyResult<()> {
    let (uid, mime, name) = Python::attach(|py| {
        let app = py.import("mcp_files")?;
        let normalize = py.import("chat_project_files")?.getattr("_source_name")?;
        let (mime, name) = mcp_copy_title(
            entry.bind(py).cast()?,
            app.getattr("_PATH_MIME")?.cast()?,
            app.getattr("media")?.getattr("EXT")?.cast()?,
            &normalize,
        )?;
        Ok::<_, PyErr>((task.getattr(py, "user_id")?, mime.unbind(), name.unbind()))
    })?;
    let response = io
        .wait(|py| {
            let app = py.import("mcp_files")?;
            app.call_method1(
                "_result_response",
                (
                    &uid,
                    server,
                    step.bind(py).get_item("tool")?,
                    entry,
                    app.getattr("_NO_RANGE")?,
                ),
            )
        })
        .await?;
    let sections = Python::attach(|py| {
        let sections = py.import("mcp_sections")?;
        if !response
            .bind(py)
            .is_instance(&sections.getattr("ArtifactStream")?)?
        {
            return Err(PyConnectionError::new_err("MCP file response"));
        }
        Ok(sections.unbind())
    })?;
    let saved = io
        .wait(|py| {
            let response = response.bind(py);
            if !response.getattr("status_code")?.eq(200)? {
                return Err(PyConnectionError::new_err("MCP file response"));
            }
            py.import("media")?.call_method1(
                "save_stream",
                (
                    &uid,
                    response.getattr("body_iterator")?,
                    &mime,
                    &name,
                    sections.getattr(py, "DOWNLOAD_MAX")?,
                ),
            )
        })
        .await;
    let closed = io
        .wait(|py| response.bind(py).getattr("stack")?.call_method0("aclose"))
        .await;
    let saved = match saved {
        Ok(saved) => saved,
        Err(e) => {
            closed?;
            return Err(e);
        }
    };
    let result = closed.and_then(|_| {
        Python::attach(|py| {
            let app = py.import("mcp_files")?;
            let actions = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("_copy_server")?,
                py.import("chat_project_files")?
                    .getattr("save_chat_results")?,
            );
            mcp_publish_copy(
                &py.import("state")?.getattr("DB")?,
                task.bind(py),
                step.bind(py),
                saved.bind(py),
                name.bind(py),
                actions,
            )
        })
    });
    if let Err(e) = result {
        io.wait(|py| {
            py.import("media")?
                .call_method1("delete_async", (uid, saved))
        })
        .await?;
        return Err(e);
    }
    Python::attach(|py| {
        entry.bind(py).set_item("local_media", saved)?;
        entry.bind(py).set_item("mime", mime)
    })
}

#[pyfunction]
fn mcp_keep_files(task: Value, server: Value, step: Value, copies: Py<McpResultCopies>) -> Task {
    Task::new(move |io| async move {
        while let Some((key, entry)) = Python::attach(|py| {
            Ok::<_, PyErr>(
                copies
                    .try_borrow_mut(py)?
                    .__next__(py)?
                    .map(|(key, entry)| (key.unbind(), entry.unbind())),
            )
        })? {
            let result = keep_one(&io, &task, &server, &step, &entry).await;
            Python::attach(|py| {
                let app = py.import("mcp_files")?;
                let result = result
                    .and_then(|()| copies.try_borrow(py)?.saved(key.bind(py), entry.bind(py)));
                match result {
                    Err(e)
                        if e.is_instance_of::<PyOSError>(py)
                            || e.matches(py, &app.getattr("HTTPException")?)?
                            || e.matches(py, &py.import("sqlite3")?.getattr("Error")?)?
                            || e.matches(py, &app.getattr("media")?.getattr("StorageError")?)? =>
                    {
                        step.bind(py)
                            .set_item("artifact_store_warning", app.getattr("RESULT_COPY_FAILED")?)
                    }
                    other => other,
                }
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn mcp_accept_media(
    request: Value,
    chat: Value,
    uid: i64,
    row: Value,
    description: (Value, Value),
    recheck: Value,
    uuid: Value,
) -> Task {
    Task::new(move |io| async move {
        let (name, mime) = description;
        let limit = io
            .wait(|py| {
                py.import("mcp_files")?
                    .call_method1("media_limit", (uid, row))
            })
            .await?;
        let too_big = Python::attach(|py| {
            let app = py.import("mcp_files")?;
            let errors = (
                app.getattr("HTTPException")?,
                app.getattr("NO_SERVER")?,
                app.getattr("MEDIA_BIG")?,
            );
            let detail = mcp_media_budget(
                &request.bind(py).getattr("headers")?,
                limit.bind(py),
                errors,
            )?;
            app.getattr("operations")?.call_method1("check", (uid,))?;
            Ok::<_, PyErr>(detail.unbind())
        })?;
        let saved = io
            .wait(|py| {
                let input = request.bind(py).call_method0("stream")?;
                py.import("media")?
                    .call_method1("save_stream", (uid, input, &mime, &name, limit))
            })
            .await;
        let id = Python::attach(|py| {
            let app = py.import("mcp_files")?;
            let media = app.getattr("media")?;
            match saved {
                Err(e) if e.matches(py, &media.getattr("TooBig")?)? => Err(PyErr::from_value(
                    app.call_method1("HTTPException", (413, too_big))?,
                )),
                Err(e) if e.matches(py, &media.getattr("StorageError")?)? => {
                    let detail = obj!(py, "code" => "storage", "message" => e.value(py).str()?);
                    Err(PyErr::from_value(
                        app.call_method1("HTTPException", (503, detail))?,
                    ))
                }
                other => other,
            }
        })?;
        let result = Python::attach(|py| {
            let app = py.import("mcp_files")?;
            let checks = (
                recheck.into_bound(py),
                app.getattr("operations")?.getattr("check")?,
                app.getattr("chat")?.getattr("_chat_row")?,
            );
            let providers = (uuid.into_bound(py), app.getattr("clock")?.getattr("NOW")?);
            let file = (
                name.into_bound(py),
                mime.into_bound(py),
                id.bind(py).clone(),
            );
            let db = app.getattr("state")?.getattr("DB")?;
            mcp_add_media(
                &db,
                uid,
                request.bind(py),
                chat.bind(py),
                file,
                checks,
                providers,
            )
            .map(|item| item.into_any().unbind())
        });
        let cleanup = result
            .as_ref()
            .is_err_and(|e| Python::attach(|py| e.is_instance_of::<PyException>(py)));
        if cleanup {
            io.wait(|py| py.import("media")?.call_method1("delete_async", (uid, id)))
                .await?;
        }
        result
    })
}

#[pyfunction]
pub(crate) fn mcp_release_media(uid: i64, ids: Value) -> Task {
    Task::new(move |io| async move {
        let ids = Python::attach(|py| {
            ids.bind(py)
                .try_iter()?
                .map(|entry| entry.map(Bound::unbind))
                .collect::<PyResult<Vec<_>>>()
        })?;
        for id in ids {
            let used = Python::attach(|py| {
                py.import("media")?
                    .call_method1("referenced", (uid, &id))?
                    .is_truthy()
            })?;
            if !used {
                io.wait(|py| py.import("media")?.call_method1("delete_async", (uid, id)))
                    .await?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn copy_in_time(
    _timer: Value,
    task: Value,
    server: Value,
    step: Value,
    copies: Py<McpResultCopies>,
) -> Task {
    mcp_keep_files(task, server, step, copies)
}

#[pyfunction]
fn mcp_keep_results(task: Value, step: Value) -> Task {
    Task::new(move |io| async move {
        let plan = Python::attach(|py| -> PyResult<_> {
            let app = py.import("mcp_files")?;
            let plan = McpResultCopies::plan(
                task.bind(py),
                step.bind(py),
                &app.getattr("_copy_server")?,
                &app.getattr("HTTPException")?,
                &app.getattr("RESULT_COPY_FAILED")?,
                &py.import("clock")?.getattr("NOW")?,
                app.getattr("RESULT_COPY_SEC")?.extract()?,
            )?;
            Ok(plan.map(|(server, timeout, copies)| (server.unbind(), timeout, copies)))
        })?;
        let Some((server, timeout, copies)) = plan else {
            return Ok(Python::attach(|py| py.None()));
        };
        let result = io
            .wait(|py| {
                let timer = py.import("asyncio")?.call_method1("timeout", (timeout,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        timer,
                        wrap_pyfunction!(copy_in_time, py)?,
                        &task,
                        server,
                        &step,
                        copies,
                    ),
                )
            })
            .await;
        Python::attach(|py| {
            let app = py.import("mcp_files")?;
            let step = step.bind(py);
            if let Err(e) = result {
                if !e.is_instance_of::<PyTimeoutError>(py) {
                    return Err(e);
                }
                step.set_item("artifact_store_warning", app.getattr("RESULT_COPY_FAILED")?)?;
            }
            if step.contains("artifact_store_warning")? {
                let chat: String = task.bind(py).getattr("chat_id")?.extract()?;
                app.getattr("log")?.call_method1(
                    "info",
                    (
                        "чат %s: часть результатов MCP %d осталась на сервере",
                        chat.chars().take(8).collect::<String>(),
                        step.get_item("sid")?,
                    ),
                )?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn mcp_save_consent<'py>(
    uid: &Obj<'py>,
    chat: &str,
    body: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = uid.py();
    let app = py.import("mcp_files")?;
    let lookup = app.getattr("chat")?.getattr("_chat_row")?;
    let row = lookup.call1((uid, chat))?;
    let checks = (
        app.getattr("mcp_client")?,
        app.getattr("cleaner_route")?.getattr("dialog_routed")?,
        app.getattr("access")?.getattr("tool_allowed")?,
        app.getattr("mcp_sources")?.getattr("stamp")?,
        app.getattr("_consent")?,
    );
    let labels = (app.getattr("UPLOAD")?, app.getattr("REFUSED")?.extract()?);
    mcp_allow_files(
        &py.import("state")?.getattr("DB")?,
        uid,
        &row,
        body,
        labels,
        checks,
    )?;
    let label = if body.getattr("allow")?.is_truthy()? {
        "разрешены"
    } else {
        "нет"
    };
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: MCP %d — файлы диалога %s",
            chat.chars().take(8).collect::<String>(),
            body.getattr("server_id")?,
            label,
        ),
    )?;
    let latest = lookup.call1((uid, chat))?;
    let state = app.call_method1("consent_state", (uid, latest))?;
    Ok(obj!(py,"mcp_file_consent"=>state))
}

#[pyfunction]
fn mcp_upload_chat_media(uid: i64, chat: String, request: Value) -> Task {
    Task::new(move |io| async move {
        let item = io
            .wait(|py| {
                let app = py.import("mcp_files")?;
                let row = app
                    .getattr("chat")?
                    .call_method1("_chat_row", (uid, &chat))?;
                let transforms = (
                    app.getattr("unquote")?,
                    app.getattr("documents")?.getattr("nfc")?,
                );
                let errors = (app.getattr("HTTPException")?, app.getattr("NOT_MEDIA")?);
                let (name, mime) = mcp_media_fields(
                    &request.bind(py).getattr("headers")?,
                    app.getattr("NAME_MAX")?.extract()?,
                    app.getattr("forms")?.getattr("AUDIO_EXT")?.cast()?,
                    transforms,
                    errors,
                )?;
                let details = (name.into_py_any(py)?, mime.into_py_any(py)?);
                let check = app.getattr("auth")?.getattr("recheck")?;
                let uuid = app.getattr("uuid")?.getattr("uuid4")?;
                let operation = mcp_accept_media(
                    request,
                    (&chat).into_py_any(py)?,
                    uid,
                    row.unbind(),
                    details,
                    check.unbind(),
                    uuid.unbind(),
                );
                py.import("studio_native")?
                    .call_method1("execute", (operation,))
            })
            .await?;
        Python::attach(|py| {
            let id: String = item.bind(py).get_item("id")?.extract()?;
            py.import("mcp_files")?.getattr("log")?.call_method1(
                "info",
                (
                    "чат %s: медиа диалога %s, %d байт",
                    chat.chars().take(8).collect::<String>(),
                    id.chars().take(8).collect::<String>(),
                    item.bind(py).get_item("size")?,
                ),
            )?;
            Ok(item)
        })
    })
}

#[pyfunction]
fn mcp_recycle_chat_media<'py>(uid: i64, chat: &Obj<'py>, item: &Obj<'py>) -> PyResult<()> {
    let py = chat.py();
    let files = py.import("mcp_files")?;
    let app = files.getattr("chat")?;
    app.call_method1("_chat_row", (uid, chat))?;
    let db = py.import("state")?.getattr("DB")?;
    if !mcp_trash_media(
        &db,
        uid,
        chat,
        item,
        &app.getattr("_busy")?,
        &py.import("clock")?.getattr("NOW")?,
    )? {
        return Err(PyErr::from_value(
            app.call_method1("_gone", ("такого вложения нет",))?,
        ));
    }
    let short =
        |id: &Obj<'_>| -> PyResult<String> { Ok(id.extract::<&str>()?.chars().take(8).collect()) };
    files.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: медиа диалога %s в корзине",
            short(chat)?,
            short(item)?,
        ),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_keep_results, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_save_consent, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_chat_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_recycle_chat_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_accept_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_release_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_send_artifact, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_keep_files, m)?)
}
