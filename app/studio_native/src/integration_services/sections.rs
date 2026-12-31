//! Обработчики MCP разделов. Адрес файла выводится только из контракта.
//! Передача соединения странице возможна после проверки заголовков и диапазона.
use super::{Task, Value};
use crate::integration_flows::{mcp_file_bytes, mcp_release_media};
use crate::mcp_activity::{mcp_deleted_result, mcp_remove_media};
use crate::mcp_job_policy::mcp_section_invocation;
use crate::mcp_pipeline::mcp_tool_error;
use crate::mcp_task_flow::{mcp_artifact_headers, mcp_artifact_response, mcp_delete_history};
use crate::mcp_transfer_policy::mcp_status_list;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

#[pyfunction]
fn mcp_all_status(uid: Value) -> Task {
    Task::new(move |io| async move {
        let items = Python::attach(|py| {
            let options = obj!(py, "enabled_only"=>true);
            py.import("mcp_client")?
                .call_method("servers", (&uid,), Some(&options))
                .map(Bound::unbind)
        })?;
        let statuses = io
            .wait(|py| {
                let get = py.import("mcp_contracts")?.getattr("_status_of")?;
                let calls = items
                    .bind(py)
                    .try_iter()?
                    .map(|i| get.call1((i?, &uid)))
                    .collect::<PyResult<Vec<_>>>()?;
                py.import("asyncio")?
                    .call_method1("gather", PyTuple::new(py, calls)?)
            })
            .await?;
        Python::attach(|py| {
            Ok(mcp_status_list(items.bind(py), statuses.bind(py))?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn cancel_checked(_timer: Value, session: Value, job: Value, target: Value) -> Task {
    Task::new(move |io| async move {
        let lookup =
            Python::attach(|py| job.call_method1(py, "cancel_catalog", (&session, target)))?;
        if !Python::attach(|py| lookup.is_none(py)) {
            let catalog = io.wait(|py| Ok(lookup.into_bound(py))).await?;
            let cancel = Python::attach(|py| {
                job.call_method1(py, "cancel", (session, catalog.getattr(py, "tools")?))
            })?;
            if !Python::attach(|py| cancel.is_none(py)) {
                io.wait(|py| Ok(cancel.into_bound(py))).await?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn mcp_cancel_chat(session: Value, job: Value, target: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let timeout = py.import("mcp_sections")?.getattr("DISCOVERY_TIMEOUT")?;
                let timer = py.import("asyncio")?.call_method1("timeout", (timeout,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        timer,
                        wrap_pyfunction!(cancel_checked, py)?,
                        session,
                        job,
                        target,
                    ),
                )
            })
            .await;
        Python::attach(|py| match result {
            Err(e)
                if e.is_instance_of::<PyTimeoutError>(py)
                    || e.matches(py, &py.import("mcp_sections")?.getattr("HTTPException")?)? =>
            {
                Ok(py.None())
            }
            other => other,
        })
    })
}

// Проверка вызывается из checked_headers после сверки каталога непосредственно перед отправкой.
#[pyfunction]
fn before_call(
    session: &Obj<'_>,
    name: &Obj<'_>,
    args: &Obj<'_>,
    service: bool,
    allow: &Obj<'_>,
) -> PyResult<()> {
    let py = session.py();
    mcp_section_invocation(
        session,
        name,
        args,
        service,
        allow,
        &py.import("access")?.getattr("tool_allowed")?,
        py.import("mcp_client")?.as_any(),
    )
}

#[pyfunction]
fn mcp_tool_request(
    session: Value,
    name: String,
    args: Value,
    timeout: Value,
    section: bool,
    allow: Value,
) -> Task {
    Task::new(move |io| async move {
        let result = io.wait(|py| {
            let check = if section || !allow.is_none(py) {
                Some(py.import("functools")?.call_method1("partial",
                    (wrap_pyfunction!(before_call, py)?, &session, &name, &args, section, allow))?)
            } else {
                None
            };
            let params = obj!(py, "name"=>&name, "arguments"=>args);
            let options = obj!(py, "max_bytes"=>py.import("mcp_sections")?.getattr("RESULT_MAX")?,
                "timeout"=>timeout, "on_call"=>check);
            session.bind(py).call_method("rpc", ("tools/call", params), Some(&options))
        }).await?;
        Python::attach(|py| {
            if let Some(issue) = mcp_tool_error(&name, result.bind(py).cast()?)? {
                return Err(PyErr::from_value(
                    py.import("mcp_client")?.call_method1("refused", issue)?,
                ));
            }
            Ok(result)
        })
    })
}

#[pyfunction]
fn mcp_section_start(section: String, sid: Value, request: Value, limit: u64) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                if section == "chat" {
                    return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                        "refused",
                        ("Для модели MCP откройте диалог", "not_found", 404),
                    )?));
                }
                py.import("forms")?
                    .call_method1("read_body", (&request, limit))
            })
            .await;
        io.wait(|py| {
            let app = py.import("mcp_sections")?;
            let input = raw.and_then(|data| {
                app.getattr("RunIn")?
                    .call_method1("model_validate_json", (data,))
            });
            let body = match input {
                Err(e) if e.matches(py, &app.getattr("ValidationError")?)? => {
                    return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                        "refused",
                        ("Неверные параметры инструмента MCP", "invalid", 422),
                    )?));
                }
                other => other?,
            };
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            app.call_method1("run_tool", (section, sid, uid, body))
        })
        .await
    })
}

#[pyfunction]
fn mcp_run_choices(section: Value, session: Value, listed: Value, uid: Value, item: Value) -> Task {
    Task::new(move |io| async move {
        let (tools, chosen) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("mcp_sections")?;
            let sid = session.getattr(py, "sid")?;
            let options = obj!(py, "uid"=>&uid, "sid"=>&sid, "item"=>item);
            let available = app.call_method("supported", (&section, &listed), Some(&options))?;
            let tools = py.get_type::<PyList>().call1((available,))?;
            let chosen = app.call_method1("model_selection", (sid, &section))?;
            Ok((tools.unbind(), chosen.unbind()))
        })?;
        if !Python::attach(|py| chosen.is_none(py)) {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("section_models", (section, session, &tools, listed, uid))
            })
            .await?;
        }
        Python::attach(|py| {
            py.import("mcp_sections")?
                .call_method1("restrict_tools", (tools, chosen))
                .map(Bound::unbind)
        })
    })
}

fn bad_range(py: Python<'_>, headers: Option<Bound<'_, PyDict>>) -> PyResult<Value> {
    let options = obj!(py, "status_code"=>416);
    if let Some(headers) = headers {
        options.set_item("headers", headers)?;
    }
    py.import("mcp_sections")?
        .call_method("Response", (), Some(&options))
        .map(Bound::unbind)
}

#[pyfunction]
fn mcp_relay(
    stack: Value,
    session: Value,
    aid: String,
    mime: Value,
    request: Value,
    name: Value,
) -> Task {
    Task::new(move |io| async move {
        let Some((url, headers)) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("mcp_sections")?;
            let url =
                app.call_method1("endpoint", (&session, format!("/artifacts/{aid}/content")))?;
            let headers = mcp_artifact_headers(
                session.bind(py),
                request.bind(py),
                &py.import("httpx")?.getattr("Headers")?,
            )?;
            Ok(headers.map(|h| (url.unbind(), h.unbind())))
        })?
        else {
            return Python::attach(|py| bad_range(py, None));
        };
        let response = io.wait(|py| {
            let app = py.import("mcp_sections")?;
            let source = app.call_method("SimpleNamespace", (), Some(&obj!(py, "id"=>session.getattr(py, "sid")?)))?;
            let options = obj!(py, "keyless"=>true, "headers"=>headers, "timeout"=>py.import("mcp_client")?.getattr("TIMEOUT")?);
            let context = py.import("upstream")?.call_method("stream", (source, "GET", url), Some(&options))?;
            stack.bind(py).call_method1("enter_async_context", (context,))
        }).await;
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let refused = py.import("mcp_client")?.getattr("refused")?;
            let response = match response {
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)?
                        || e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)? =>
                {
                    return Err(PyErr::from_value(refused.call1(("Файл MCP недоступен",))?));
                }
                other => other?.into_bound(py),
            };
            let maximum = app.getattr("DOWNLOAD_MAX")?.extract()?;
            let headers = mcp_artifact_response(
                &response,
                mime.bind(py),
                name.bind(py),
                maximum,
                &app.getattr("INLINE_MIME")?,
                py.import("media")?.as_any(),
                (refused, app.getattr("GONE_FILE")?),
            )?;
            let status = response.getattr("status_code")?;
            if status.eq(416)? {
                return bad_range(py, Some(headers));
            }
            let bytes = response.call_method0("aiter_bytes")?.unbind();
            let content = py
                .import("studio_native")?
                .call_method1("stream", (mcp_file_bytes(bytes, Some(maximum as usize)),))?;
            let options = obj!(py, "media_type"=>mime, "status_code"=>status, "headers"=>headers);
            app.call_method(
                "ArtifactStream",
                (stack.call_method0(py, "pop_all")?, content),
                Some(&options),
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn mcp_archive_artifact(
    session: Value,
    aid: Value,
    mime: Value,
    name: Value,
    maximum: Value,
) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let app = py.import("mcp_sections")?;
                let request = app.call_method(
                    "SimpleNamespace",
                    (),
                    Some(&obj!(py,"headers"=>PyDict::new(py))),
                )?;
                app.call_method(
                    "relay",
                    (&session, aid, &mime, request),
                    Some(&obj!(py,"name"=>&name)),
                )
            })
            .await?;
        if !Python::attach(|py| {
            reply
                .bind(py)
                .is_instance(&py.import("mcp_sections")?.getattr("ArtifactStream")?)
        })? {
            return Err(PyValueError::new_err("artifact response"));
        }
        let result = io
            .wait(|py| {
                if !reply.bind(py).getattr("status_code")?.eq(200)? {
                    return Err(PyValueError::new_err("incomplete artifact"));
                }
                let bytes = mcp_file_bytes(reply.getattr(py, "body_iterator")?, None);
                let chunks = py
                    .import("studio_native")?
                    .call_method1("stream", (bytes,))?;
                py.import("media")?.call_method1(
                    "save_stream",
                    (session.getattr(py, "uid")?, chunks, mime, name, maximum),
                )
            })
            .await;
        io.wait(|py| reply.bind(py).getattr("stack")?.call_method0("aclose"))
            .await?;
        result
    })
}

#[pyfunction]
fn mcp_remove_history(request: Value, uid: Value, section: String, rid: Value) -> Task {
    Task::new(move |io| async move {
        let media = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let row = app.call_method1("history_row", (&uid, &section, &rid))?;
            let ids = mcp_delete_history(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                &section,
                &row,
                &app.getattr("HISTORY_ACTIVE")?,
                &py.import("mcp_client")?.getattr("refused")?,
            )?;
            Ok::<_, PyErr>(ids.map(|v| v.into_any().unbind()))
        })?;
        let Some(media) = media else {
            return io
                .wait(|py| {
                    py.import("transcripts")?
                        .call_method1("delete", (rid, request))
                })
                .await;
        };
        io.wait(|py| {
            py.import("studio_native")?
                .call_method1("execute", (mcp_release_media(uid.extract(py)?, media),))
        })
        .await?;
        Python::attach(|py| {
            py.import("mcp_sections")?
                .call_method("Response", (), Some(&obj!(py,"status_code"=>204)))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn mcp_purge_gallery(uid: Value, item: Value) -> Task {
    Task::new(move |io| async move {
        let row = Python::attach(|py| {
            mcp_deleted_result(
                &py.import("state")?.getattr("DB")?,
                item.bind(py),
                uid.bind(py),
            )
            .map(Bound::unbind)
        })?;
        if !Python::attach(|py| row.is_none(py)) {
            io.wait(|py| {
                let row = row.bind(py);
                let kind = if row.get_item("section")?.eq("photo")? { "images" } else { "videos" };
                let params = obj!(py,"source_id"=>row.get_item("source_media_id")?,"mask_id"=>row.get_item("mask_id")?,"share_kind"=>kind);
                py.import("mcp_sections")?.call_method("delete_gallery_file", (row,), Some(&params))
            }).await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn mcp_purge_chat_media(uid: i64, item: Value) -> Task {
    Task::new(move |io| async move {
        let row = Python::attach(|py| {
            mcp_remove_media(&py.import("state")?.getattr("DB")?, uid, item.bind(py))
                .map(Bound::unbind)
        })?;
        if Python::attach(|py| row.is_none(py)) {
            return Ok(Python::attach(|py| py.None()));
        }
        let media = Python::attach(|py| row.bind(py).get_item("media_id").map(Bound::unbind))?;
        if !Python::attach(|py| {
            py.import("media")?
                .call_method1("referenced", (uid, &media))?
                .is_truthy()
        })? {
            io.wait(|py| {
                py.import("media")?
                    .call_method1("delete_async", (uid, media))
            })
            .await?;
        }
        Python::attach(|py| {
            let chat = row.bind(py).get_item("chat_id")?.extract::<String>()?;
            let id = item.extract::<String>(py)?;
            py.import("mcp_files")?.getattr("log")?.call_method1(
                "info",
                (
                    "чат %s: медиа диалога %s удалено",
                    chat.chars().take(8).collect::<String>(),
                    id.chars().take(8).collect::<String>(),
                ),
            )?;
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_all_status, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cancel_chat, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_tool_request, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_start, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_run_choices, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_relay, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_archive_artifact, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_remove_history, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_purge_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_purge_chat_media, m)?)
}
