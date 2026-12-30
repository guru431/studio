//! HTTP-передача «Моих файлов». До передачи ответа клиенту всем владеет
//! AsyncExitStack, включая сеанс MCP. Для предпросмотра документа читаем весь
//! источник с пределом, для изображений и аудио продолжаем выдачу по частям.
use crate::async_task::{Io, Task, Value};
use crate::bounded_body::read_limited;
use crate::download_tickets::personal_download;
use crate::link_delivery::file_request_headers;
use crate::personal_delivery::personal_upload_reply;
use crate::personal_flow::personal_file_stream;
use crate::personal_listing::personal_document_preview;
use crate::personal_preview::{
    personal_available, personal_preview_source, personal_storage_entry,
};
use crate::personal_requests::{
    personal_chunk_request, personal_request_range, personal_stream_response,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyConnectionError, PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

fn missing(py: Python<'_>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("my_files")?.call_method0("_not_found")?,
    ))
}

async fn close(io: &Io, session: &Value) -> PyResult<()> {
    io.wait(|py| session.bind(py).call_method0("close")).await?;
    Ok(())
}

#[pyfunction]
fn personal_features(item: Value, uid: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| {
            if !item.bind(py).get_item("enabled")?.is_truthy()? {
                return Err(PyErr::from_value(
                    py.import("my_files")?
                        .call_method1("_not_found", ("Подключение MCP выключено",))?,
                ));
            }
            py.import("mcp_client")?
                .call_method("Session", (item,), Some(&obj!(py,"uid"=>uid)))
                .map(Bound::unbind)
        })?;
        let features = io
            .wait(|py| {
                py.import("mcp_contracts")?
                    .call_method1("server_features", (&session,))
            })
            .await;
        let result = Python::attach(|py| {
            let files = features?.getattr(py, "files")?;
            if files.is_none(py) {
                return Err(PyErr::from_value(py.import("my_files")?.call_method1(
                    "_not_found",
                    ("У сервера MCP нет «Моих файлов»",),
                )?));
            }
            (&session, files).into_py_any(py)
        });
        if result.is_err() {
            close(&io, &session).await?;
        }
        result
    })
}

fn inspect(item: Value, uid: Value, storage: bool) -> Task {
    Task::new(move |io| async move {
        if storage {
            let session = Python::attach(|py| {
                py.import("mcp_client")?
                    .call_method("Session", (&item,), Some(&obj!(py,"uid"=>uid)))
                    .map(Bound::unbind)
            })?;
            let reply = io
                .wait(|py| {
                    let app = py.import("my_files")?;
                    let args = (
                        &session,
                        "list",
                        obj!(py,"path"=>""),
                        app.getattr("LIST_MAX")?,
                    );
                    app.call_method(
                        "_post",
                        args,
                        Some(&obj!(py,"timeout"=>app.getattr("STORAGE_SEC")?)),
                    )
                })
                .await;
            let result = Python::attach(|py| {
                let row = personal_storage_entry(item.bind(py), reply?.bind(py))?;
                Ok::<_, PyErr>(row.into_any().unbind())
            });
            close(&io, &session).await?;
            return Python::attach(|py| match result {
                Err(e) if e.is_instance_of::<PyException>(py) => Ok(py.None()),
                other => other,
            });
        }
        let info = io
            .wait(|py| {
                py.import("my_files")?
                    .call_method1("_features", (&item, uid))
            })
            .await;
        let info = match info {
            Err(err) if Python::attach(|py| err.is_instance_of::<PyException>(py)) => {
                return Ok(Python::attach(|py| py.None()));
            }
            other => other?,
        };
        let (session, files) = Python::attach(|py| info.bind(py).extract::<(Value, Value)>())?;
        close(&io, &session).await?;
        Python::attach(|py| (item, files).into_py_any(py))
    })
}

#[pyfunction]
fn personal_catalog(uid: Value, storage: bool) -> Task {
    Task::new(move |io| async move {
        let items = if storage {
            io.wait(|py| py.import("my_files")?.call_method1("_declared", (&uid,)))
                .await?
        } else {
            Python::attach(|py| {
                py.import("mcp_client")?
                    .call_method("servers", (&uid,), Some(&obj!(py,"enabled_only"=>true)))
                    .map(Bound::unbind)
            })?
        };
        let found = io
            .wait(|py| {
                let execute = py.import("studio_native")?.getattr("execute")?;
                let calls = items
                    .bind(py)
                    .try_iter()?
                    .map(|entry| {
                        let entry = entry?;
                        let item = if storage { entry.get_item(0)? } else { entry };
                        execute.call1((inspect(item.unbind(), uid.clone_ref(py), storage),))
                    })
                    .collect::<PyResult<Vec<_>>>()?;
                py.import("asyncio")?
                    .call_method1("gather", PyTuple::new(py, calls)?)
            })
            .await?;
        Python::attach(|py| {
            Ok(personal_available(found.bind(py).cast()?)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn personal_fetch(
    stack: Value,
    session: Value,
    route: Value,
    extra: Value,
    request: Value,
    details: (Value, Value, Value),
) -> Task {
    Task::new(move |io| async move {
        let (name, missing, inline) = details;
        let headers = Python::attach(|py| -> PyResult<_> {
            stack
                .bind(py)
                .call_method1("push_async_callback", (session.getattr(py, "close")?,))?;
            let base = session
                .bind(py)
                .call_method("headers", (), Some(&obj!(py,"rpc"=>false)))?;
            let range = request
                .bind(py)
                .getattr("headers")?
                .call_method1("get", ("range", ""))?;
            Ok(
                file_request_headers(base.cast()?, extra.bind(py).cast()?, range.extract()?)?
                    .map(Bound::unbind),
            )
        })?;
        let Some(headers) = headers else {
            return Python::attach(|py| {
                py.import("my_files")?
                    .call_method("Response", (), Some(&obj!(py,"status_code"=>416)))
                    .map(Bound::unbind)
            });
        };
        let response = io.wait(|py| {
            let app = py.import("my_files")?;
            let conn = app.call_method("SimpleNamespace",(),Some(&obj!(py,"id"=>session.getattr(py,"sid")?)))?;
            let url = py.import("mcp_sections")?.call_method1("endpoint",(&session,route))?;
            let options = obj!(py,"keyless"=>true,"headers"=>headers,"timeout"=>py.import("mcp_client")?.getattr("TIMEOUT")?);
            let opened = py.import("upstream")?.call_method("stream",(conn,"GET",url),Some(&options))?;
            stack.bind(py).call_method1("enter_async_context",(opened,))
        }).await;
        Python::attach(|py| {
            let mcp = py.import("mcp_client")?;
            let response = match response {
                Err(err)
                    if err.is_instance_of::<PyValueError>(py)
                        || err.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
                        || err.is_instance(
                            py,
                            &py.import("upstream")?.getattr("UpstreamRefused")?,
                        ) =>
                {
                    return Err(PyErr::from_value(
                        mcp.call_method1("refused", ("Файл MCP недоступен",))?,
                    ));
                }
                other => other?,
            };
            let media = py.import("media")?;
            let status = response.bind(py).getattr("status_code")?.extract::<u16>()?;
            let outgoing = personal_stream_response(
                response.bind(py),
                name.bind(py),
                inline.bind(py),
                missing.bind(py),
                &mcp.getattr("refused")?,
                &media.getattr("disposition")?,
            )?;
            let options = obj!(py,"status_code"=>status,"headers"=>outgoing);
            if status == 416 {
                return py
                    .import("my_files")?
                    .call_method("Response", (), Some(&options))
                    .map(Bound::unbind);
            }
            let transfer = personal_file_stream(
                request,
                session,
                response,
                media.getattr("CHUNK")?.extract()?,
            );
            let chunks = py
                .import("studio_native")?
                .call_method1("stream", (transfer,))?;
            if inline.is_truthy(py)? {
                options.set_item("media_type", inline)?;
            } else {
                options.set_item("media_type", "application/octet-stream")?;
            }
            py.import("mcp_sections")?
                .call_method(
                    "ArtifactStream",
                    (stack.call_method0(py, "pop_all")?, chunks),
                    Some(&options),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn personal_remote_preview(session: Value, path: String, request: Value) -> Task {
    Task::new(move |io| async move {
        let input = Python::attach(|py| -> PyResult<_> {
            let app = py.import("my_files")?;
            let preview = personal_preview_source(
                &path,
                request.bind(py),
                &app.getattr("preview_kind")?,
                &app.getattr("SimpleNamespace")?,
            )?;
            Ok(preview.map(|(kind, name, headers, context, doc)| {
                (kind.unbind(), name, headers.unbind(), context.unbind(), doc)
            }))
        })?;
        let Some((kind, name, headers, context, document)) = input else {
            close(&io, &session).await?;
            return Python::attach(|py| Err(missing(py)?));
        };
        let reply = io
            .wait(|py| {
                let app = py.import("my_files")?;
                let inline = (!document).then_some(&kind);
                app.call_method(
                    "_stream",
                    (
                        session,
                        "/files/content",
                        headers,
                        context,
                        &name,
                        app.getattr("_not_found")?,
                    ),
                    Some(&obj!(py,"inline"=>inline)),
                )
            })
            .await?;
        if !document {
            return Ok(reply);
        }
        Python::attach(|py| -> PyResult<()> {
            if !reply
                .bind(py)
                .is_instance(&py.import("mcp_sections")?.getattr("ArtifactStream")?)?
            {
                return Err(missing(py)?);
            }
            Ok(())
        })?;
        let content = io
            .wait(|py| {
                let limit = py.import("my_files")?.getattr("PREVIEW_MAX")?.extract()?;
                let reader = read_limited(&reply.bind(py).getattr("body_iterator")?, limit)?;
                py.import("studio_native")?
                    .call_method1("execute", (reader,))
            })
            .await;
        io.wait(|py| reply.bind(py).getattr("stack")?.call_method0("aclose"))
            .await?;
        io.wait(|py| {
            let data = match content {
                Err(err) if err.is_instance_of::<PyConnectionError>(py) => {
                    return Err(missing(py)?);
                }
                Ok(data) if data.is_none(py) => {
                    return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                        "refused",
                        ("Файл слишком велик для предпросмотра", "too_large", 413),
                    )?));
                }
                other => other?,
            };
            py.import("my_files")?
                .call_method1("render_document_preview", (kind, name, data))
        })
        .await
    })
}

#[pyfunction]
fn personal_render_preview(kind: Value, name: Value, content: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let app = py.import("my_files")?;
                let readers = (
                    py.import("ocr_render")?.getattr("render_page")?,
                    py.import("documents")?.getattr("extract")?,
                );
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        wrap_pyfunction!(personal_document_preview, py)?,
                        kind,
                        name,
                        content,
                        app.getattr("PREVIEW_MEDIA")?,
                        app.getattr("PREVIEW_TEXT")?,
                        readers,
                    ),
                )
            })
            .await;
        Python::attach(|py| {
            let app = py.import("my_files")?;
            let result = match result {
                Err(err)
                    if err.is_instance(py, &py.import("documents")?.getattr("DocumentError")?)
                        || err.is_instance(py, &py.import("ocr_render")?.getattr("ScanError")?) =>
                {
                    return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                        "refused",
                        ("Не удалось открыть предпросмотр файла", "invalid", 422),
                    )?));
                }
                other => other?,
            };
            let (png, value) = result.bind(py).extract::<(bool, Value)>()?;
            let headers =
                obj!(py,"Cache-Control"=>"private, no-store","X-Content-Type-Options"=>"nosniff");
            let options = obj!(py,"headers"=>headers);
            if png {
                options.set_item("media_type", "image/png")?;
                app.call_method("Response", (value,), Some(&options))
                    .map(Bound::unbind)
            } else {
                app.call_method("JSONResponse", (obj!(py,"text"=>value),), Some(&options))
                    .map(Bound::unbind)
            }
        })
    })
}

#[pyfunction]
fn personal_download_ticket(request: Value, sid: Value, encoded: Value) -> Task {
    Task::new(move |io| async move {
        let (session, kind, value) = Python::attach(|py| {
            py.import("my_files")?
                .call_method1("_redeem", (&request, sid, encoded))?
                .extract::<(Value, String, Value)>()
        })?;
        if kind == "preview" && Python::attach(|py| value.bind(py).is_instance_of::<PyString>()) {
            return io
                .wait(|py| {
                    py.import("my_files")?
                        .call_method1("preview_file", (session, value, request))
                })
                .await;
        }
        let target = Python::attach(|py| {
            personal_download(&kind, value.bind(py)).map(|target| {
                target.map(|(route, extra, name)| (route, extra.unbind(), name.unbind()))
            })
        })?;
        let Some((route, extra, name)) = target else {
            close(&io, &session).await?;
            return Python::attach(|py| Err(missing(py)?));
        };
        io.wait(|py| {
            let app = py.import("my_files")?;
            app.call_method1(
                "_stream",
                (
                    session,
                    route,
                    extra,
                    request,
                    name,
                    app.getattr("_not_found")?,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn send_chunk(
    server: Value,
    path: String,
    header: Value,
    request: Value,
    total: u64,
    data: Value,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let server = server.bind(py);
            let client = py.import("mcp_client")?;
            let incoming = request.bind(py).getattr("headers")?;
            let sizes = (total, data.bind(py).len()?);
            let (headers, timeout) = personal_chunk_request(
                &path,
                header.bind(py),
                &incoming,
                sizes,
                &server.get_item(1)?,
                &client.getattr("TIMEOUT")?,
                &client.getattr("refused")?,
            )?;
            let options = obj!(py,"content"=>data,"headers"=>headers,"timeout"=>timeout);
            py.import("mcp_contracts")?.call_method(
                "call",
                (server.get_item(0)?, "PUT", "/files/upload"),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn personal_upload_chunk(sid: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (path, header, limit, length, total) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("my_files")?;
            let headers = request.bind(py).getattr("headers")?;
            let name = headers.call_method1("get", ("x-studio-name", ""))?;
            let path = app.call_method1("_path", (app.call_method1("unquote", (name,))?,))?;
            let header = headers.call_method1("get", ("content-range", ""))?;
            let limit = app.getattr("CHUNK")?.extract()?;
            let (length, total) = personal_request_range(
                header.extract()?,
                limit,
                &py.import("mcp_client")?.getattr("refused")?,
            )?;
            Ok((path.unbind(), header.unbind(), limit, length, total))
        })?;
        let data = io
            .wait(|py| {
                py.import("forms")?
                    .call_method1("read_body", (&request, limit))
            })
            .await?;
        let reply = io
            .wait(|py| {
                if data.bind(py).len()? as u64 != length {
                    return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                        "refused",
                        ("Длина куска не совпадает с Content-Range", "invalid", 422),
                    )?));
                }
                let server = py
                    .import("my_files")?
                    .call_method1("_server", (&request, sid))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        server,
                        wrap_pyfunction!(send_chunk, py)?,
                        path,
                        header,
                        request,
                        total,
                        data,
                    ),
                )
            })
            .await?;
        Python::attach(|py| {
            let reply = reply.bind(py);
            Ok(personal_upload_reply(
                reply.get_item(0)?.extract()?,
                &reply.get_item(1)?,
                &py.import("fastapi")?.getattr("HTTPException")?,
                &py.import("mcp_contracts")?.getattr("_failed")?,
            )?
            .into_any()
            .unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_features, m)?)?;
    m.add_function(wrap_pyfunction!(personal_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(personal_fetch, m)?)?;
    m.add_function(wrap_pyfunction!(personal_remote_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_render_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_download_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(personal_upload_chunk, m)?)?;
    Ok(())
}
