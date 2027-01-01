//! Получение файлов с повторной проверкой доступа, проверка всего снимка
//! до выдачи диапазона и выбор источника локального предпросмотра.
use crate::{
    async_task::{Task, Value},
    download_tickets::personal_preview_store,
    file_blocks::LinkDigest,
    personal_delivery::personal_stream_live,
    personal_files::personal_preview_text,
    personal_listing::personal_snapshot_sent,
    personal_requests::{
        personal_link_attempt, personal_link_response, personal_preview_plan,
        personal_utf8_preview, snapshot_writable,
    },
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn personal_capture(
    response: &Obj<'_>,
    expected: Option<u64>,
    snapshot: Value,
    limits: (usize, u64),
    hooks: (Value, Value, Value, Value),
) -> PyResult<Task> {
    let (directory, usage, write, gone) = hooks;
    personal_link_response(response, gone.bind(response.py()))?;
    let stream = response.call_method1("aiter_bytes", (limits.0,))?;
    let iter = stream.call_method0("__aiter__")?.unbind();
    Ok(Task::new(move |io| async move {
        let mut digest = LinkDigest::new(expected);
        while let Some(chunk) = io.next(&iter).await? {
            let save = Python::attach(|py| {
                let bytes: &[u8] = chunk.bind(py).extract()?;
                digest.update(py, bytes)?;
                snapshot_writable(
                    snapshot.bind(py),
                    bytes.len(),
                    directory.bind(py),
                    limits.1,
                    usage.bind(py),
                    gone.bind(py),
                )
            })?;
            if save {
                io.wait(|py| {
                    write
                        .bind(py)
                        .call1((snapshot.getattr(py, "write")?, chunk))
                })
                .await?;
            }
        }
        Python::attach(|py| digest.finish()?.into_py_any(py))
    }))
}

#[pyfunction]
fn personal_verify_link(py: Python<'_>, db: Value, body: Value, request: Value) -> PyResult<Task> {
    let app = py.import("my_files")?;
    let shares = app.getattr("chat_shares")?;
    let mail = app.getattr("email_accounts")?;
    let row = personal_link_attempt(
        db.bind(py),
        request.bind(py),
        &body.getattr(py, "token")?.into_bound(py),
        (
            app.getattr("FAILS")?.extract()?,
            app.getattr("FAIL_SEC")?.extract()?,
        ),
        (
            shares.getattr("_same_origin")?,
            mail.getattr("throttle")?,
            app.getattr("_ip")?,
        ),
        (
            app.getattr("TOKEN_RE")?,
            app.getattr("security")?.getattr("digest")?,
            app.getattr("clock")?.getattr("NOW")?,
            app.getattr("_gone")?,
        ),
        (
            app.getattr("HTTPException")?,
            shares.getattr("PUBLIC_HEADERS")?,
        ),
    )?
    .unbind();
    let app = app.unbind();
    Ok(Task::new(move |io| async move {
        if Python::attach(|py| row.is_none(py)) {
            let verified = io
                .wait(|py| {
                    py.import("project_links")?
                        .call_method1("verified", (body, request))
                })
                .await?;
            return Python::attach(|py| {
                let (project, entries): (Value, Value) = verified.extract(py)?;
                let name = project.bind(py).get_item("name")?;
                (&project, name, entries).into_py_any(py)
            });
        }
        let (session, path, name): (Value, Value, Value) =
            Python::attach(|py| app.bind(py).call_method1("_resolve", (&row,))?.extract())?;
        let verified = io
            .wait(|py| {
                app.bind(py)
                    .call_method1("_link_metadata", (&session, &row, path))
            })
            .await;
        io.wait(|py| session.bind(py).call_method0("close")).await?;
        verified?;
        Python::attach(|py| {
            let app = app.bind(py);
            let ip = app.call_method1("_ip", (request,))?;
            app.getattr("email_accounts")?
                .call_method1("refund", ("file_link", ip))?;
            (&row, name, row.bind(py).get_item("size")?).into_py_any(py)
        })
    }))
}

#[pyfunction]
pub(super) fn personal_local_preview(
    py: Python<'_>,
    uid: i64,
    mid: Value,
    name: Value,
    selected: (Value, Value),
) -> PyResult<Task> {
    let app = py.import("my_files")?;
    let key = (uid, &mid).into_py_any(py)?;
    let office = app.getattr("office_preview")?;
    let cache = app.getattr("OFFICE_CACHE")?.cast_into::<PyDict>()?;
    let now = app.getattr("clock")?.getattr("NOW")?;
    let limits = (
        app.getattr("media")?.getattr("WEB_PREVIEW_MAX")?,
        app.getattr("PREVIEW_MAX")?,
        office.getattr("LIMIT")?,
    );
    let plan = personal_preview_plan(
        key.bind(py),
        name.bind(py),
        (selected.0.into_bound(py), selected.1.into_bound(py)),
        limits,
        &cache,
        (
            app.getattr("preview_kind")?,
            app.getattr("_not_found")?,
            now.clone(),
        ),
    )?;
    let (kind, web, page, limit, cached, suffix): (
        String,
        bool,
        Option<Value>,
        usize,
        Option<Value>,
        Option<String>,
    ) = plan.extract()?;
    let (office, cache, now, app) = (office.unbind(), cache.unbind(), now.unbind(), app.unbind());
    Ok(Task::new(move |io| async move {
        let mut data = match cached {
            Some(data) => data,
            None => {
                io.wait(|py| {
                    app.bind(py)
                        .call_method1("_preview_bytes", (uid, mid, limit))
                })
                .await?
            }
        };
        if let Some(suffix) = suffix {
            let converted = io
                .wait(|py| office.bind(py).call_method1("convert", (data, suffix)))
                .await;
            data = Python::attach(|py| {
                let result = match converted {
                    Err(e) if e.is_instance(py, &office.bind(py).getattr("PreviewError")?) => {
                        let mcp = app.bind(py).getattr("mcp")?;
                        return Err(PyErr::from_value(mcp.call_method1(
                            "refused",
                            ("Не удалось открыть предпросмотр файла", "invalid", 422),
                        )?));
                    }
                    other => other?,
                };
                personal_preview_store(
                    cache.bind(py),
                    key.bind(py),
                    now.bind(py).call0()?.extract::<f64>()? + 120.0,
                    result.bind(py),
                    4,
                )?;
                Ok(result)
            })?;
        }
        if let Some(page) = page {
            let result = io
                .wait(|py| {
                    let app = app.bind(py);
                    let renderer = app.getattr("core")?.getattr("personal_preview_page")?;
                    let errors = (
                        app.getattr("_not_found")?,
                        app.getattr("mcp")?.getattr("refused")?,
                    );
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (renderer, data, page, app.getattr("ocr_render")?, errors),
                    )
                })
                .await?;
            return Python::attach(|py| {
                let (png, headers): (Value, Value) = result.extract(py)?;
                Ok(app
                    .bind(py)
                    .call_method(
                        "Response",
                        (png,),
                        Some(&obj!(py,"media_type"=>"image/png","headers"=>headers)),
                    )?
                    .unbind())
            });
        }
        if web {
            return Python::attach(|py| {
                let app = app.bind(py);
                let text = personal_utf8_preview(
                    data.bind(py).extract()?,
                    &app.getattr("mcp")?.getattr("refused")?,
                )?;
                let document = personal_preview_text(&kind, &text.into_bound_py_any(py)?)?;
                Ok(app.call_method1("web_preview", (document,))?.unbind())
            });
        }
        io.wait(|py| {
            app.bind(py)
                .call_method1("render_document_preview", (kind, name, data))
        })
        .await
    }))
}

#[pyfunction]
pub(super) fn personal_file_stream(
    request: Value,
    session: Value,
    response: Value,
    chunk_size: usize,
) -> Task {
    Task::new(move |io| async move {
        let sent = async {
            let blocks = Python::attach(|py| {
                response
                    .bind(py)
                    .call_method("aiter_bytes", (), Some(&obj!(py,"chunk_size"=>chunk_size)))?
                    .call_method0("__aiter__")
                    .map(Bound::unbind)
            })?;
            while let Some(block) = io.next(&blocks).await? {
                let live = Python::attach(|py| {
                    personal_stream_live(
                        request.bind(py),
                        session.bind(py),
                        &py.import("lock_policy")?.getattr("stream_live")?,
                        &py.import("mcp_client")?.getattr("row")?,
                    )
                })?;
                if !live {
                    break;
                }
                io.emit(block).await?;
            }
            Ok::<_, PyErr>(())
        }
        .await;
        Python::attach(|py| match sent {
            Ok(()) => Ok(py.None()),
            Err(e) if e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?) => Err(
                pyo3::exceptions::PyConnectionError::new_err("MCP file transfer was interrupted"),
            ),
            Err(e) => Err(e),
        })
    })
}

#[pyfunction]
pub(super) fn personal_range_stream(
    snapshot: Value,
    start: u64,
    length: u64,
    lid: Value,
    session: Value,
    chunk: u64,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("audio")?
                .call_method1("file_io", (snapshot.getattr(py, "seek")?, start))
        })
        .await?;
        let mut remaining = length;
        while remaining > 0 {
            let block = io
                .wait(|py| {
                    py.import("audio")?.call_method1(
                        "file_io",
                        (snapshot.getattr(py, "read")?, chunk.min(remaining)),
                    )
                })
                .await?;
            remaining = Python::attach(|py| {
                personal_snapshot_sent(
                    block.bind(py),
                    remaining,
                    (
                        lid.bind(py).clone(),
                        session.bind(py).clone(),
                        py.import("my_files")?.getattr("_require_live_link")?,
                    ),
                )
            })?;
            io.emit(block).await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(personal_file_stream, m)?)?;
    m.add_function(wrap_pyfunction!(personal_range_stream, m)?)?;
    m.add_function(wrap_pyfunction!(personal_local_preview, m)?)?;
    m.add_function(wrap_pyfunction!(personal_capture, m)?)?;
    m.add_function(wrap_pyfunction!(personal_verify_link, m)?)?;
    Ok(())
}
