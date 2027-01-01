//! Получение и публикация документов. Контекст Cleaner остаётся у одного
//! запроса. Для чтения, подготовки страниц и формирования файлов используется пул.
use super::{network_error, prefix, processing_uploads::save};
use crate::{
    async_task::{Io, Task, Value},
    document_exchange::{document_transport_error, translation_rejection},
    document_queues::{scan_gateway_reply, scan_gateway_request},
    recording_operations::recording_to_chat,
    scan_lifecycle::scan_leased,
    scan_requests::{document_chat_file, scan_chat_input},
    scan_updates::scan_layer_pages,
    sqlite::Obj,
    translation_io::TranslationStream,
    translation_service::{translation_detect_reply, translation_model_body},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

fn translation_call<'py>(
    conn: &Obj<'py>,
    model: &Obj<'py>,
    text: &str,
    system: Option<&str>,
    remote: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = conn.py();
    let app = py.import("translate_text")?;
    let body = translation_model_body(conn, model, text, system, None)?;
    let seconds = app.getattr(if system.is_some() {
        "READ_SEC"
    } else {
        "DETECT_SEC"
    })?;
    let timeout =
        app.getattr("httpx")?
            .call_method("Timeout", (seconds,), Some(&obj!(py,"connect"=>30)))?;
    let fields = obj!(py,"json"=>body,"timeout"=>timeout);
    if !remote.is_none() {
        let cleaner = app.getattr("cleaner_route")?;
        fields.set_item("remote", remote)?;
        let route = "/chat/completions";
        return if system.is_some() {
            cleaner.call_method("stream", (conn, route), Some(&fields))
        } else {
            cleaner.call_method("request", (conn, "POST", route), Some(&fields))
        };
    }
    let url = app
        .getattr("connections")?
        .call_method1("chat_url", (conn,))?;
    let operation = if system.is_some() {
        "stream"
    } else {
        "request"
    };
    app.getattr("upstream")?
        .call_method(operation, (conn, "POST", url), Some(&fields))
}

#[pyfunction]
fn translation_guess_language(conn: Value, model: Value, text: String, remote: Value) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                translation_call(conn.bind(py), model.bind(py), &text, None, remote.bind(py))
            })
            .await;
        Python::attach(|py| match response {
            Err(e)
                if network_error(py, &e)?
                    || e.is_instance(
                        py,
                        &py.import("translate_text")?.getattr("HTTPException")?,
                    ) =>
            {
                Ok(py.None())
            }
            other => translation_detect_reply(other?.bind(py))?.into_py_any(py),
        })
    })
}

#[pyfunction]
fn translation_read_lines(reply: Value, conn: Value, routed: bool, delta: Value) -> Task {
    Task::new(move |io| async move {
        if !Python::attach(|py| reply.bind(py).getattr("status_code")?.eq(200))? {
            io.wait(|py| reply.bind(py).call_method0("aread")).await?;
            Python::attach(|py| translation_rejection(reply.bind(py), conn.bind(py), routed))?;
        }
        let lines = Python::attach(|py| {
            reply
                .bind(py)
                .call_method0("aiter_lines")?
                .call_method0("__aiter__")
                .map(Bound::unbind)
        })?;
        let mut stream = TranslationStream::default();
        while let Some(line) = io.next(&lines).await? {
            if !Python::attach(|py| stream.receive(line.bind(py).extract()?, delta.bind(py)))? {
                break;
            }
        }
        Python::attach(|py| Py::new(py, stream).map(Py::into_any))
    })
}

fn transport_error(
    py: Python<'_>,
    error: PyErr,
    conn: Value,
    scan: bool,
    routed: bool,
) -> PyResult<Value> {
    if network_error(py, &error)?
        || (!scan && error.is_instance(py, &py.import("translate_text")?.getattr("HTTPException")?))
    {
        return Err(PyErr::from_value(document_transport_error(
            error.value(py).as_any(),
            conn.bind(py),
            scan,
            routed,
        )?));
    }
    Err(error)
}

#[pyfunction]
fn translation_stream_chunk(
    conn: Value,
    model: Value,
    text: String,
    system: String,
    remote: Value,
    delta: Value,
    context: String,
) -> Task {
    let (connection, routed) = Python::attach(|py| (conn.clone_ref(py), !remote.is_none(py)));
    let run = move |io: Io| async move {
        let result = io
            .wait(|py| {
                let opened = translation_call(
                    conn.bind(py),
                    model.bind(py),
                    &text,
                    Some(&system),
                    remote.bind(py),
                )?;
                let native = py.import("studio_native")?;
                let callback = native.getattr("core")?.getattr("translation_read_lines")?;
                native.call_method1(
                    "within",
                    (opened, callback, &conn, !remote.is_none(py), delta),
                )
            })
            .await?;
        // Проверяем finish_reason только после закрытия HTTP-потока.
        Python::attach(|py| {
            result
                .bind(py)
                .cast::<TranslationStream>()?
                .try_borrow()?
                .complete(py, &text, &context)?
                .into_py_any(py)
        })
    };
    crate::processing_api::request(run, move |py, e| {
        transport_error(py, e, connection, false, routed)
    })
}

#[pyfunction]
fn scan_request_page(
    conn: Value,
    png: Value,
    prompt: String,
    model: Value,
    handwriting: bool,
) -> Task {
    let connection = Python::attach(|py| conn.clone_ref(py));
    let run = move |io: Io| async move {
        let (markdown, timeout, body) = Python::attach(|py| {
            let app = py.import("ocr")?;
            let note = app.getattr("HANDWRITING")?;
            scan_gateway_request(
                conn.bind(py),
                png.bind(py),
                &prompt,
                model.bind(py),
                (
                    app.getattr("PROMPT")?.extract()?,
                    app.getattr("RETRY_PROMPT")?.extract()?,
                ),
                (
                    (
                        app.getattr("PAGE_TIMEOUT_SEC")?.extract()?,
                        app.getattr("S06_PAGE_TIMEOUT_SEC")?.extract()?,
                    ),
                    app.getattr("MAX_TOKENS")?.extract()?,
                ),
                (
                    app.getattr("sections")?.getattr("links")?,
                    app.getattr("model_options")?.getattr("api_id")?,
                    app.getattr("prompt_catalog")?.getattr("render")?,
                ),
                &app.getattr("OcrError")?,
                if handwriting {
                    Some(note.extract()?)
                } else {
                    None
                },
            )
            .map(|(markdown, timeout, body)| (markdown, timeout, body.unbind()))
        })?;
        let reply = io
            .wait(|py| {
                let url = format!("{}/pages/ocr", conn.bind(py).getattr("base_url")?);
                py.import("upstream")?.call_method(
                    "request",
                    (&conn, "POST", url),
                    Some(&obj!(py,"timeout"=>timeout,"json"=>body)),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("ocr")?;
            scan_gateway_reply(
                reply.bind(py),
                conn.bind(py),
                markdown,
                py.import("upstream")?.as_any(),
                (
                    app.getattr("EMPTY")?.extract()?,
                    app.getattr("ocr_quality")?.getattr("REPEAT")?.extract()?,
                ),
                (
                    app.getattr("Busy")?,
                    app.getattr("OcrError")?,
                    app.getattr("PageFailed")?,
                ),
            )
            .map(Bound::unbind)
        })
    };
    crate::processing_api::request(run, move |py, e| {
        transport_error(py, e, connection, true, false)
    })
}

#[pyfunction]
fn scan_wait_release(uid: i64, tasks: Value) -> Task {
    Task::new(move |io| wait_release(io, uid, tasks))
}

pub(crate) async fn wait_release(io: Io, uid: i64, mut tasks: Value) -> PyResult<Value> {
    while Python::attach(|py| -> PyResult<_> {
        Ok(tasks.is_truthy(py)? && scan_leased(py.import("ocr")?.getattr("LEASED")?.cast()?, uid)?)
    })? {
        let pair = io
            .wait(|py| {
                let aio = py.import("asyncio")?;
                aio.call_method(
                    "wait",
                    (tasks,),
                    Some(&obj!(py,"return_when"=>aio.getattr("FIRST_COMPLETED")?)),
                )
            })
            .await?;
        tasks = Python::attach(|py| pair.bind(py).get_item(1).map(Bound::unbind))?;
    }
    Ok(Python::attach(|py| py.None()))
}

#[pyfunction]
fn scan_build_pdf(uid: i64, row: Value) -> Task {
    Task::new(move |io| async move {
        let (sid, source) = Python::attach(|py| -> PyResult<_> {
            let row = row.bind(py);
            Ok((
                row.get_item("id")?.unbind(),
                row.get_item("source_media_id")?.unbind(),
            ))
        })?;
        let source = if Python::attach(|py| source.is_truthy(py))? {
            io.wait(|py| py.import("ocr")?.call_method1("_file", (uid, source)))
                .await?
        } else {
            Python::attach(|py| py.None())
        };
        let pages: Vec<Value> = Python::attach(|py| {
            scan_layer_pages(&py.import("state")?.getattr("DB")?, sid.bind(py))?.extract()
        })?;
        let mut plan = Vec::with_capacity(pages.len());
        for page in pages {
            let result = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            py.import("ocr")?.getattr("_layer_lines")?,
                            &page,
                            !source.is_none(py),
                        ),
                    )
                })
                .await?;
            let (layer, image): (Value, bool) = Python::attach(|py| result.extract(py))?;
            if image {
                let data = io
                    .wait(|py| {
                        py.import("ocr")?
                            .call_method1("_file", (uid, page.bind(py).get_item("media_id")?))
                    })
                    .await?;
                Python::attach(|py| layer.bind(py).setattr("image", data))?;
            }
            plan.push(layer);
        }
        let result = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("ocr_pdf")?.getattr("build")?, source, plan),
                )
            })
            .await;
        Python::attach(|py| match result {
            Err(e) if e.is_instance_of::<PyException>(py) => {
                let app = py.import("ocr")?;
                app.getattr("log")?.call_method1(
                    "info",
                    ("ocr %s: PDF со слоем не собран", prefix(sid.bind(py))?),
                )?;
                let detail = obj!(py,"code"=>"pdf","message"=>app.getattr("LAYER_BROKEN")?);
                Err(PyErr::from_value(
                    app.call_method1("HTTPException", (422, detail))?,
                ))
            }
            result => result,
        })
    })
}

#[pyfunction]
fn scan_export_file(uid: i64, sid: Value, format: String, lang: Value) -> Task {
    Task::new(move |io| async move {
        let (row, stem) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("ocr")?;
            let row = app.call_method1("_readable", (uid, &sid))?;
            let stem = app
                .call_method1("_stem", (row.get_item("name")?,))?
                .extract::<String>()?;
            Ok((row.unbind(), stem))
        })?;
        let (data, name): (Value, String) = if format == "pdf" {
            let bytes = io
                .wait(|py| py.import("ocr")?.call_method1("_layer_pdf", (uid, row)))
                .await?;
            (bytes, format!("{stem}.pdf"))
        } else {
            let result = io
                .wait(|py| {
                    let app = py.import("ocr")?;
                    let exports = app.getattr("exports")?;
                    let title = exports.call_method1("word", ("Таблица {}", &lang, "{}"))?;
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            app.getattr("core")?.getattr("scan_download")?,
                            app.call_method1("_page_list", (sid,))?,
                            stem,
                            format,
                            lang,
                            exports.getattr("ENGLISH")?,
                            exports.getattr("server_word")?,
                            title,
                        ),
                    )
                })
                .await?;
            Python::attach(|py| {
                if result.is_none(py) {
                    let detail = obj!(py,"code"=>"no_tables","message"=>"в документе нет таблиц");
                    return Err(PyErr::from_value(
                        py.import("ocr")?
                            .call_method1("HTTPException", (409, detail))?,
                    ));
                }
                result.extract(py)
            })?
        };
        Python::attach(|py| {
            let ext = name.rsplit('.').next().unwrap_or_default();
            let mime = if ext == "pdf" {
                "application/pdf".into_py_any(py)?
            } else {
                py.import("exports")?
                    .getattr("TYPES")?
                    .get_item(ext)?
                    .unbind()
            };
            let disposition = py.import("media")?.call_method1("disposition", (name,))?;
            let headers =
                obj!(py, "Content-Disposition" => disposition, "Cache-Control" => "no-store");
            (data, mime, headers).into_py_any(py)
        })
    })
}

async fn recording_text(io: &Io, uid: i64, id: &Value) -> PyResult<(String, Value, Value)> {
    let row = Python::attach(|py| -> PyResult<_> {
        let row = py.import("transcripts")?.call_method1("_done", (uid, id))?;
        py.import("mcp_sections")?
            .call_method1("require_media_share", (&row,))?;
        Ok(row.unbind())
    })?;
    let result = io
        .wait(|py| {
            py.import("transcripts")?
                .call_method1("result_of", (uid, &row))
        })
        .await?;
    Python::attach(|py| {
        let app = py.import("transcripts")?;
        let segments = app.call_method1("view", (&row, result))?;
        let full = py.import("exports")?.call_method1("txt", (segments,))?;
        let (name, text) = recording_to_chat(
            row.bind(py),
            full.extract()?,
            py.import("documents")?
                .getattr("TEXT_MAX_CHARS")?
                .extract()?,
            &app.getattr("HTTPException")?,
        )?;
        Ok((
            name,
            PyBytes::new(py, text.as_bytes()).into_any().unbind(),
            text.into_py_any(py)?,
        ))
    })
}

#[pyfunction]
fn document_to_chat(uid: i64, id: Value, recording: bool) -> Task {
    Task::new(move |io| async move {
        let (name, data, text) = if recording {
            recording_text(&io, uid, &id).await?
        } else {
            Python::attach(|py| -> PyResult<_> {
                let (name, data, text) = scan_chat_input(uid, id.bind(py))?;
                Ok((
                    name,
                    PyBytes::new(py, &data).into_any().unbind(),
                    text.unbind(),
                ))
            })?
        };
        let (name, mime) = Python::attach(|py| -> PyResult<_> {
            let mime = if recording {
                "text/plain"
            } else {
                "text/markdown"
            };
            Ok((name.into_py_any(py)?, mime.into_py_any(py)?))
        })?;
        let mid = save(
            &io,
            uid,
            data,
            mime,
            Python::attach(|py| name.clone_ref(py)),
        )
        .await?;
        Python::attach(|py| {
            let item = document_chat_file(
                &py.import("state")?.getattr("DB")?,
                uid,
                (
                    name.into_bound(py),
                    mid.into_bound(py),
                    text.bind(py).clone(),
                ),
                recording.then(|| id.bind(py)),
            )?;
            let (module, message) = if recording {
                ("transcripts", "вложение %s: из расшифровки %s, %d знаков")
            } else {
                ("ocr", "вложение %s: из распознавания %s, %d знаков")
            };
            py.import(module)?.getattr("log")?.call_method1(
                "info",
                (
                    message,
                    prefix(&item.as_any().get_item("id")?)?,
                    prefix(id.bind(py))?,
                    text.bind(py).len()?,
                ),
            )?;
            Ok(item.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_guess_language, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_lines, m)?)?;
    m.add_function(wrap_pyfunction!(translation_stream_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(scan_request_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_wait_release, m)?)?;
    m.add_function(wrap_pyfunction!(scan_build_pdf, m)?)?;
    m.add_function(wrap_pyfunction!(scan_export_file, m)?)?;
    m.add_function(wrap_pyfunction!(document_to_chat, m)?)
}
