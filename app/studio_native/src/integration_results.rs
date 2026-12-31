//! Получение результата MCP от исходного поставщика или из доступной локальной копии.
use crate::async_task::{Io, Task, Value};
use crate::bounded_body::{BoundedBody, read_limited};
use crate::mcp_file_bridge::mcp_locate_result;
use crate::mcp_job_policy::mcp_result_location;
use crate::mcp_pipeline::mcp_inline_audio;
use crate::mcp_protocol::mcp_contract_body;
use crate::mcp_section_media::{
    mcp_audio_files, mcp_srt_request, mcp_srt_text, mcp_transcript_fallback,
};
use crate::mcp_transfer_policy::{mcp_contract_headers, mcp_transcript_source};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyConnectionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

fn gone(py: Python<'_>) -> PyResult<PyErr> {
    let app = py.import("mcp_files")?;
    let detail = obj!(py, "code"=>"gone","message"=>app.getattr("GONE")?);
    Ok(PyErr::from_value(
        app.call_method1("HTTPException", (404, detail))?,
    ))
}

fn name<'py>(entry: &Obj<'py>) -> PyResult<Obj<'py>> {
    let name = entry.call_method1("get", ("name",))?;
    if name.is_truthy()? {
        Ok(name)
    } else {
        "".into_bound_py_any(entry.py())
    }
}

#[pyfunction]
fn mcp_result_response(
    uid: Value,
    server: Value,
    tool: Value,
    entry: Value,
    request: Value,
) -> Task {
    Task::new(move |io| async move {
        let (target, mime) = Python::attach(|py| {
            let app = py.import("mcp_files")?;
            let sections = app.getattr("mcp_sections")?;
            let rules = (
                sections.getattr("ARTIFACT_ID")?,
                sections.getattr("TICKET_MIME")?,
            );
            let checks = (
                app.getattr("access")?.getattr("tool_allowed")?,
                app.getattr("_valid_output")?,
            );
            let source = mcp_result_location(
                uid.bind(py),
                server.bind(py),
                tool.bind(py),
                entry.bind(py),
                rules,
                checks,
            )?;
            let Some((target, mime)) = source else {
                return Err(gone(py)?);
            };
            Ok((target.unbind(), mime.unbind()))
        })?;
        if Python::attach(|py| mime.is_none(py)) {
            let source = io
                .wait(|py| {
                    py.import("my_files")?
                        .call_method1("_features", (server, uid))
                })
                .await?;
            return io
                .wait(|py| {
                    let app = py.import("my_files")?;
                    let session = source.bind(py).get_item(0)?;
                    let headers = obj!(py, "X-Studio-Path"=>app.call_method1("_b64",(target,))?);
                    let label = name(entry.bind(py))?;
                    app.call_method1(
                        "_stream",
                        (
                            session,
                            "/files/content",
                            headers,
                            request,
                            label,
                            app.getattr("_not_found")?,
                        ),
                    )
                })
                .await;
        }
        io.wait(|py| {
            let session = py.import("mcp_client")?.call_method(
                "Session",
                (server,),
                Some(&obj!(py,"uid"=>uid)),
            )?;
            let options = obj!(py,"name"=>name(entry.bind(py))?);
            py.import("mcp_sections")?.call_method(
                "relay",
                (session, target, mime, request),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn mcp_deliver_result(
    request: Value,
    chat: Value,
    position: (Value, Value, Value),
    preview: bool,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("mcp_files")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let row = app
                .getattr("chat")?
                .call_method1("_chat_row", (&uid, chat))?;
            let db = app.getattr("state")?.getattr("DB")?;
            let checks = (
                app.getattr("chat_result")?,
                app.getattr("mcp_client")?.getattr("row")?,
                app.getattr("mcp_sources")?.getattr("stamp")?,
                app.getattr("access")?.getattr("tool_allowed")?,
            );
            let position = (
                position.0.into_bound(py),
                position.1.into_bound(py),
                position.2.into_bound(py),
            );
            let inline = app.getattr("mcp_sections")?.getattr("INLINE_MIME")?;
            let Some((mode, local, entry, server, tool)) =
                mcp_locate_result(&db, &uid, &row, position, preview, &inline, checks)?
            else {
                return Err(gone(py)?);
            };
            match mode {
                "preview" => {
                    let files = py.import("my_files")?;
                    app.getattr("lock_policy")?
                        .call_method1("require_media", (&uid, &local))?;
                    let name = entry.call_method1("get", ("name", ""))?;
                    let mime = entry.call_method1("get", ("mime", ""))?;
                    let kind = files.call_method1("stored_preview_kind", (&name, mime))?;
                    files.call_method(
                        "local_preview",
                        (uid, local, name),
                        Some(&obj!(py,"kind"=>kind)),
                    )
                }
                "inline" | "download" => {
                    let how = if mode == "inline" { "" } else { "1" };
                    let options = obj!(py,"cache"=>"no-store","download"=>how);
                    app.getattr("media")?.call_method(
                        "serve",
                        (uid, local, request),
                        Some(&options),
                    )
                }
                _ => app.call_method1("_result_response", (uid, server, tool, entry, request)),
            }
        })
        .await
    })
}

fn refused(py: Python<'_>, text: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("mcp_client")?.call_method1("refused", (text,))?,
    ))
}

fn network_error(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
    Ok(e.is_instance_of::<PyValueError>(py)
        || e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?)
}

#[pyfunction]
fn read_bounded(response: Value, limit: usize, subtitle: bool) -> Task {
    Task::new(move |io| async move {
        let code = Python::attach(|py| response.getattr(py, "status_code"))?;
        if subtitle && !Python::attach(|py| code.bind(py).eq(200))? {
            return Ok(Python::attach(|py| py.None()));
        }
        let data = io
            .wait(|py| {
                let bytes = response.bind(py).call_method0("aiter_bytes")?;
                py.import("studio_native")?
                    .call_method1("execute", (read_limited(&bytes, limit)?,))
            })
            .await?;
        if subtitle {
            Ok(data)
        } else {
            Python::attach(|py| (code, data).into_py_any(py))
        }
    })
}

#[pyfunction]
fn mcp_read_contract(
    session: Value,
    route: Value,
    headers: Value,
    timeout: Value,
    limit: usize,
    request: Option<(Value, Value)>,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("mcp_sections")?;
            let conn = app.call_method(
                "SimpleNamespace",
                (),
                Some(&obj!(py,"id"=>session.getattr(py,"sid")?)),
            )?;
            let url = app.call_method1("endpoint", (session, route))?;
            let options = obj!(py,"keyless"=>true,"headers"=>headers,"timeout"=>timeout);
            let (method, subtitle) = if let Some((method, content)) = request {
                options.set_item("content", content)?;
                (method, false)
            } else {
                ("GET".into_py_any(py)?, true)
            };
            let context = py.import("upstream")?.call_method(
                "stream",
                (conn, method, url),
                Some(&options),
            )?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    context,
                    wrap_pyfunction!(read_bounded, py)?,
                    limit,
                    subtitle,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn mcp_server_features(session: Value) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let app = py.import("mcp_sources")?;
                app.call_method1("catalog", (session, app.getattr("LIST_SEC")?))
            })
            .await;
        Python::attach(|py| {
            let features = reply.and_then(|catalog| {
                py.import("mcp_contracts")?
                    .call_method1("features", (catalog,))
                    .map(Bound::unbind)
            });
            match features {
                Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                    Err(refused(py, "MCP не ответил вовремя")?)
                }
                other => other,
            }
        })
    })
}

#[pyfunction]
fn mcp_contract_call(
    session: Value,
    method: Value,
    path: Value,
    content: Value,
    timeout: Value,
    headers: (Value, Value),
    limit: usize,
) -> Task {
    Task::new(move |io| async move {
        let fields = Python::attach(|py| {
            mcp_contract_headers(
                session.bind(py),
                headers.0.bind(py),
                content.bind(py),
                headers.1.bind(py),
            )
            .map(Bound::unbind)
        })?;
        let reply = io
            .wait(|py| {
                let app = py.import("mcp_contracts")?;
                app.call_method1(
                    "_exchange",
                    (session, method, path, fields, content, timeout, limit),
                )
            })
            .await;
        Python::attach(|py| {
            let response = match reply {
                Err(e) if e.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)? => {
                    return Err(refused(
                        py,
                        "Адрес MCP недоступен по правилам разрешённых адресов",
                    )?);
                }
                Err(e) if e.is_instance_of::<PyTimeoutError>(py) || network_error(py, &e)? => {
                    return Err(refused(py, "MCP недоступен или вернул неверный ответ")?);
                }
                other => other?,
            };
            let (code, data) = response.bind(py).extract::<(Obj<'_>, Obj<'_>)>()?;
            if data.is_none() {
                return Err(refused(py, "Ответ MCP слишком большой")?);
            }
            (code, mcp_contract_body(&data)?).into_py_any(py)
        })
    })
}

async fn audio(io: &Io, reply: &Value) -> PyResult<Py<PyBytes>> {
    let iter = Python::attach(|py| {
        reply
            .bind(py)
            .getattr("body_iterator")?
            .call_method0("__aiter__")
            .map(Bound::unbind)
    })?;
    let mut body = BoundedBody::new(64 << 20);
    while let Some(chunk) = io.next(&iter).await? {
        if !Python::attach(|py| body.append(chunk.bind(py)))? {
            return Err(Python::attach(|py| {
                refused(py, "Аудио MCP превышает предел загрузки")
            })?);
        }
    }
    Python::attach(|py| body.take(py).map(Bound::unbind))
}

#[pyfunction]
fn mcp_download_audio(session: Value, result: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        if let Some(inline) = Python::attach(|py| {
            mcp_inline_audio(result.bind(py))?
                .map(|v| v.into_py_any(py))
                .transpose()
        })? {
            return Ok(inline);
        }
        let files = Python::attach(|py| mcp_audio_files(result.bind(py)))?;
        for (aid, mime, name) in files {
            let response = io
                .wait(|py| {
                    let app = py.import("mcp_sections")?;
                    let req = app.call_method(
                        "SimpleNamespace",
                        (),
                        Some(&obj!(py,"headers"=>PyDict::new(py))),
                    )?;
                    app.call_method(
                        "relay",
                        (&session, aid, &mime, req),
                        Some(&obj!(py,"name"=>name)),
                    )
                })
                .await?;
            let streaming = Python::attach(|py| {
                response
                    .bind(py)
                    .is_instance(&py.import("mcp_sections")?.getattr("ArtifactStream")?)
            })?;
            if !streaming {
                break;
            }
            let data = audio(&io, &response).await;
            io.wait(|py| response.bind(py).getattr("stack")?.call_method0("aclose"))
                .await?;
            let bytes = Python::attach(|py| match data {
                Err(e) if e.is_instance_of::<PyConnectionError>(py) => {
                    Err(refused(py, "Не удалось скачать звук MCP")?)
                }
                other => other,
            })?;
            if !Python::attach(|py| bytes.bind(py).as_bytes().is_empty()) {
                return Python::attach(|py| (bytes, mime).into_py_any(py));
            }
        }
        Err(Python::attach(|py| {
            refused(py, "MCP не вернул аудио озвучки")
        })?)
    })
}

async fn subtitle(io: &Io, session: &Value, data: &Value) -> PyResult<String> {
    let transfer = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let headers = app.getattr("httpx")?.getattr("Headers")?;
        let mime = app.getattr("SRT_MIME")?;
        let target = mcp_srt_request(session.bind(py), data.bind(py), mime.extract()?, &headers)?;
        Ok::<_, PyErr>(target.map(|(path, headers)| (path, headers.unbind())))
    })?;
    let Some((path, headers)) = transfer else {
        return Ok(String::new());
    };
    let raw = io
        .wait(|py| {
            py.import("mcp_sections")?
                .call_method1("_get_subtitle", (session, path, headers))
        })
        .await;
    Python::attach(|py| match raw {
        Err(e)
            if network_error(py, &e)?
                || e.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)? =>
        {
            Ok(String::new())
        }
        Ok(data) if data.is_none(py) => Ok(String::new()),
        other => Ok(mcp_srt_text(other?.bind(py).cast::<PyBytes>()?.as_bytes())),
    })
}

#[pyfunction]
fn mcp_read_subtitle(session: Value, data: Value) -> Task {
    Task::new(move |io| async move {
        let text = subtitle(&io, &session, &data).await?;
        Python::attach(|py| text.into_py_any(py))
    })
}

#[pyfunction]
fn mcp_read_segments(session: Value, result: Value, max: usize) -> Task {
    Task::new(move |io| async move {
        let (data, text, parsed) = Python::attach(|py| {
            let speech = py.import("speech")?;
            mcp_transcript_source(result.bind(py), speech.as_any(), max)?.extract::<(
                Option<Value>,
                Value,
                Value,
            )>()
        })?;
        if Python::attach(|py| parsed.is_truthy(py))? {
            return Ok(parsed);
        }
        let srt = if let Some(data) = data {
            subtitle(&io, &session, &data).await?
        } else {
            String::new()
        };
        Python::attach(|py| {
            let segment = py.import("speech")?.getattr("Segment")?;
            Ok(mcp_transcript_fallback(text.bind(py), &srt, max, &segment)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn mcp_result_turns(session: Value, result: Value, text: String) -> Task {
    Task::new(move |io| async move {
        let (data, turns) = Python::attach(|py| -> PyResult<_> {
            let data = result
                .bind(py)
                .call_method1("get", ("structuredContent",))?;
            let turns = crate::mcp_section_media::mcp_transcript_turns(&data, &text)?;
            Ok((data.unbind(), turns.map(|t| t.into_any().unbind())))
        })?;
        if let Some(turns) = turns {
            return Ok(turns);
        }
        let raw = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("_srt_file", (session, data))
            })
            .await?;
        Python::attach(|py| {
            Ok(
                crate::mcp_section_media::mcp_srt_turns(py, raw.bind(py).extract()?)?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn mcp_display_result(session: Value, section: String, result: Value) -> Task {
    Task::new(move |io| async move {
        let shown = Python::attach(|py| {
            py.import("mcp_sections")?
                .call_method1("present", (&session, &section, &result))
                .map(Bound::unbind)
        })?;
        if section == "transcribe" {
            let turns = io
                .wait(|py| {
                    let text = shown.bind(py).get_item("text")?;
                    py.import("mcp_sections")?
                        .call_method1("turns", (session, result, text))
                })
                .await?;
            Python::attach(|py| {
                if turns.is_truthy(py)? {
                    shown.bind(py).set_item("turns", turns)?;
                }
                Ok::<_, PyErr>(())
            })?;
        }
        Ok(shown)
    })
}

#[pyfunction]
fn mcp_download_ticket(section: String, token: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("mcp_sections")?;
            if section != "jobs" {
                app.call_method1("section_tools", (&section,))?;
            }
            let packet = app.call_method1("redeem", (&request, section, token, "file"))?;
            let session = packet.get_item(0)?;
            let file = packet.get_item(1)?;
            // Билеты до 0.41.0 не содержали имени.
            let name = if file.len()? > 2 {
                file.get_item(2)?.extract::<String>().unwrap_or_default()
            } else {
                String::new()
            };
            app.call_method(
                "relay",
                (session, file.get_item(0)?, file.get_item(1)?, request),
                Some(&obj!(py,"name"=>name)),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_read_contract, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_features, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_turns, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_display_result, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_download_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_response, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_deliver_result, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_call, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_download_audio, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_read_subtitle, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_read_segments, m)?)?;
    Ok(())
}
