//! Выдача экспорта и архива. Проверьте владельца повторно после конвертера,
//! а у результатов MCP — отпечаток сервера перед запросом и сессию на каждом блоке.
use crate::async_task::{Io, Task, Value};
use crate::dialog_export_io::dialog_archive_source;
use crate::dialog_exports::{ArchiveTransfer, dialog_archive_ready};
use crate::dialog_pdf::dialog_pdf_reserve;
use crate::reply_export::{chat_archive_create, chat_archive_lookup};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyConnectionError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

async fn pdf(io: &Io, snapshot: &Value, body: &Value, uid: i64) -> PyResult<Value> {
    let selection = Python::attach(|py| {
        let app = py.import("chat_exports")?;
        let selection = body.getattr(py, "selection")?;
        dialog_pdf_reserve(
            app.getattr("RUNNING")?.cast()?,
            uid,
            &app.getattr("HTTPException")?,
        )?;
        Ok::<_, PyErr>((!selection.is_none(py)).then_some(selection))
    })?;
    let result = async {
        let fragment = selection.is_some();
        let text = if let Some(text) = selection {
            text
        } else {
            io.wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("chat_exports")?.getattr("pdf_html")?,
                        snapshot,
                        body.getattr(py, "lang")?,
                    ),
                )
            })
            .await?
        };
        io.wait(|py| {
            py.import("chat_exports")?.call_method(
                "render_pdf_async",
                (text,),
                Some(&obj!(py,"selection"=>fragment)),
            )
        })
        .await
    }
    .await;
    Python::attach(|py| {
        py.import("chat_exports")?
            .getattr("RUNNING")?
            .call_method1("discard", (uid,))
            .map(|_| ())
    })?;
    result
}

#[pyfunction]
fn chat_export_file(
    snapshot: Value,
    body: Value,
    request: Value,
    section: Value,
    check: Value,
) -> Task {
    Task::new(move |io| async move {
        let is_pdf = Python::attach(|py| body.bind(py).getattr("format")?.eq("pdf"))?;
        let raw = if is_pdf {
            let uid = Python::attach(|py| {
                request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?
                    .extract()
            })?;
            pdf(&io, &snapshot, &body, uid).await?
        } else {
            Python::attach(|py| {
                let text = py
                    .import("chat_exports")?
                    .call_method1("markdown", (&snapshot, body.getattr(py, "lang")?))?;
                text.call_method1("encode", ("utf-8",)).map(Bound::unbind)
            })?
        };
        io.wait(|py| check.bind(py).call0()).await?;
        Python::attach(|py| {
            let app = py.import("chat_exports")?;
            py.import("chat_shares")?
                .call_method1("_owner_open", (request, section))?;
            let stem = app.call_method1(
                "_stem",
                (
                    snapshot.bind(py).get_item("title")?,
                    body.getattr(py, "lang")?,
                ),
            )?;
            let name = stem.add(".")?.add(body.getattr(py, "format")?)?;
            let disposition = py.import("media")?.call_method1("disposition", (name,))?;
            let headers = obj!(py, "Content-Disposition"=>disposition, "Cache-Control"=>"no-store");
            let mime = if is_pdf {
                "application/pdf"
            } else {
                "text/markdown; charset=utf-8"
            };
            app.call_method(
                "Response",
                (raw,),
                Some(&obj!(py, "media_type"=>mime, "headers"=>headers)),
            )
            .map(Bound::unbind)
        })
    })
}

async fn ready(io: &Io, plan: &Value) -> PyResult<()> {
    if Python::attach(|py| dialog_archive_ready(&plan.bind(py).get_item(2)?))? {
        io.wait(|py| py.import("takeout")?.call_method0("_share_ready"))
            .await?;
    }
    Ok(())
}

#[pyfunction]
fn chat_archive_issue(chat: Value, lang: Value, uid: Value) -> Task {
    Task::new(move |io| async move {
        let (now, plan) = Python::attach(|py| -> PyResult<_> {
            let now = py.import("clock")?.call_method0("NOW")?.extract::<f64>()?;
            let plan = py
                .import("chat_exports")?
                .call_method1("_plan", (&uid, &chat, &lang))?;
            Ok((now, plan.unbind()))
        })?;
        ready(&io, &plan).await?;
        Python::attach(|py| {
            let app = py.import("chat_exports")?;
            let token = py.import("secrets")?.call_method1("token_urlsafe", (18,))?;
            let limits = (
                app.getattr("ARCHIVE_TTL_SEC")?.extract()?,
                py.import("takeout")?.getattr("EXPORT_KEEP")?.extract()?,
            );
            chat_archive_create(
                app.getattr("ARCHIVES")?.cast()?,
                &token,
                uid.bind(py),
                chat.bind(py),
                lang.bind(py),
                now,
                limits,
            )?;
            Ok(obj!(py, "token"=>token).into_any().unbind())
        })
    })
}

#[pyfunction]
fn chat_archive_open(token: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, chat, lang, plan) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_exports")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            let held = chat_archive_lookup(
                app.getattr("ARCHIVES")?.cast()?,
                token.bind(py),
                &uid,
                now,
                app.getattr("ARCHIVE_TTL_SEC")?.extract()?,
            )?;
            let Some(held) = held else {
                return Err(PyErr::from_value(app.call_method1(
                    "HTTPException",
                    (404, py.import("media")?.getattr("GONE")?),
                )?));
            };
            let chat = held.get_item(1)?;
            let lang = held.get_item(2)?;
            let plan = app.call_method1("_plan", (&uid, &chat, &lang))?;
            Ok((uid.unbind(), chat.unbind(), lang.unbind(), plan.unbind()))
        })?;
        ready(&io, &plan).await?;
        Python::attach(|py| {
            let app = py.import("chat_exports")?;
            let takeout = py.import("takeout")?;
            let running = takeout.getattr("RUNNING")?;
            if running.contains(&uid)? {
                return Err(PyErr::from_value(
                    app.call_method1("HTTPException", (409, takeout.getattr("BUSY")?))?,
                ));
            }
            // Без await между проверкой и занятием слота. Генератор может не начаться.
            let mark = py.import("builtins")?.call_method0("object")?;
            let plan = plan.bind(py);
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            let args = (
                &uid,
                chat,
                plan.get_item(1)?,
                plan.get_item(2)?,
                plan.get_item(3)?,
                &mark,
                digest,
            );
            let stream = app.call_method1("_archive", args)?;
            py.import("weakref")?.call_method1(
                "finalize",
                (&stream, takeout.getattr("_release")?, &uid, &mark),
            )?;
            running.set_item(&uid, &mark)?;
            let name = app
                .call_method1("_stem", (plan.get_item(0)?, lang))?
                .add(".zip")?;
            let disposition = py.import("media")?.call_method1("disposition", (name,))?;
            let headers = obj!(py,"Content-Disposition"=>disposition,"Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff");
            let options = obj!(py, "media_type"=>"application/zip", "headers"=>headers);
            app.call_method("StreamingResponse", (stream,), Some(&options))
                .map(Bound::unbind)
        })
    })
}

fn source<'py>(uid: &Obj<'py>, args: &Obj<'py>) -> PyResult<Option<(Value, Value, Value)>> {
    let py = uid.py();
    let sections = py.import("mcp_sections")?;
    let rules = (
        sections.getattr("ARTIFACT_ID")?,
        sections.getattr("TICKET_MIME")?,
    );
    let handlers = (
        py.import("mcp_client")?.getattr("row")?,
        py.import("mcp_sources")?.getattr("stamp")?,
        py.import("fastapi")?.getattr("HTTPException")?,
    );
    let Some((server, mime)) = dialog_archive_source(
        uid,
        &args.get_item(0)?,
        &args.get_item(1)?,
        &args.get_item(2)?,
        &args.get_item(3)?,
        rules,
        handlers,
    )?
    else {
        return Ok(None);
    };
    let dir = py.import("state")?.getattr("CFG")?.getattr("tmp_dir")?;
    let spool =
        py.import("tempfile")?
            .call_method("TemporaryFile", (), Some(&obj!(py, "dir"=>dir)))?;
    Ok(Some((server.unbind(), mime.unbind(), spool.unbind())))
}

async fn relay(
    io: &Io,
    response: &Value,
    live: &Value,
    spool: &Value,
    transfer: &mut ArchiveTransfer,
) -> PyResult<()> {
    let iterator = Python::attach(|py| {
        response
            .bind(py)
            .getattr("body_iterator")?
            .call_method0("__aiter__")
            .map(Bound::unbind)
    })?;
    while let Some(chunk) = io.next(&iterator).await? {
        Python::attach(|py| -> PyResult<()> {
            if !transfer.append(chunk.bind(py).extract()?, live.bind(py))? {
                return Err(PyConnectionError::new_err("archive transfer stopped"));
            }
            spool.call_method1(py, "write", (chunk,))?;
            Ok(())
        })?;
    }
    Ok(())
}

#[pyfunction]
fn chat_archive_result(uid: Value, args: Value, room: u64, live: Value) -> Task {
    Task::new(move |io| async move {
        let Some((server, mime, spool)) = Python::attach(|py| source(uid.bind(py), args.bind(py)))?
        else {
            return Ok(Python::attach(|py| py.None()));
        };
        let mut transfer = ArchiveTransfer::new(room);
        let result = async {
            let response = io
                .wait(|py| {
                    let session = py.import("mcp_client")?.call_method(
                        "Session",
                        (server,),
                        Some(&obj!(py, "uid"=>uid)),
                    )?;
                    let full = py.import("chat_exports")?.getattr("_NO_RANGE")?;
                    py.import("mcp_sections")?
                        .call_method1("relay", (session, args.bind(py).get_item(2)?, mime, full))
                })
                .await?;
            if !Python::attach(|py| {
                response
                    .bind(py)
                    .is_instance(&py.import("mcp_sections")?.getattr("ArtifactStream")?)
            })? {
                return Err(PyConnectionError::new_err("unexpected answer"));
            }
            let copied = relay(&io, &response, &live, &spool, &mut transfer).await;
            io.wait(|py| response.bind(py).getattr("stack")?.call_method0("aclose"))
                .await?;
            copied
        }
        .await;
        Python::attach(|py| {
            if let Err(err) = result {
                spool.call_method0(py, "close")?;
                if err.is_instance_of::<PyConnectionError>(py)
                    || err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?)
                {
                    return Ok(py.None());
                }
                return Err(err);
            }
            spool.call_method1(py, "seek", (0,))?;
            (spool, transfer.crc, transfer.size).into_py_any(py)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_export_file, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_open, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_issue, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_result, m)?)?;
    Ok(())
}
