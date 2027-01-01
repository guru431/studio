//! Опрос MCP и запись истории. Между ожиданиями не удерживаем транзакцию базы.
use super::close;
use crate::async_task::{Io, Task, Value};
use crate::mcp_activity::mcp_saved_job;
use crate::mcp_job_policy::mcp_history_target;
use crate::mcp_pipeline::mcp_job_result;
use crate::mcp_section_media::{
    mcp_cancel_gallery, mcp_gallery_cancelled, mcp_media_finished, mcp_media_progress,
};
use crate::mcp_store::{mcp_begin_history, mcp_record_state, mcp_retry_commit};
use crate::mcp_task_flow::{mcp_watch_action, mcp_watch_failure};
use crate::mcp_work::McpDownloads;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyConnectionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

fn session(py: Python<'_>, server: Obj<'_>, uid: &Value) -> PyResult<Value> {
    py.import("mcp_client")?
        .call_method("Session", (server,), Some(&obj!(py,"uid"=>uid)))
        .map(Bound::unbind)
}

async fn call(
    io: &Io,
    session: &Value,
    method: &str,
    args: &Py<PyDict>,
    background: bool,
) -> PyResult<Value> {
    io.wait(|py| {
        let app = py.import("mcp_sections")?;
        let options = if background {
            Some(obj!(py, "timeout" => app.getattr("DISCOVERY_TIMEOUT")?))
        } else {
            None
        };
        app.call_method("call", (session, method, args), options.as_ref())
    })
    .await
}

async fn status(io: &Io, session: &Value, section: Value, jid: Value) -> PyResult<Value> {
    io.wait(|py| session.bind(py).call_method0("initialize"))
        .await?;
    let args = Python::attach(|py| Ok::<_, PyErr>(obj!(py, "job_id" => jid).unbind()))?;
    let reply = call(io, session, "job_status", &args, false).await?;
    if let Some(progress) = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let refused = app.getattr("mcp")?.getattr("refused")?;
        Ok::<_, PyErr>(
            mcp_media_progress(
                reply.bind(py).cast()?,
                &app.getattr("ACTIVE")?,
                false,
                &refused,
            )?
            .map(|v| v.into_any().unbind()),
        )
    })? {
        return Ok(progress);
    }
    let reply = call(io, session, "job_result", &args, false).await?;
    io.wait(|py| {
        let app = py.import("mcp_sections")?;
        let refused = app.getattr("mcp")?.getattr("refused")?;
        let output = mcp_media_finished(reply.bind(py).cast()?, &refused)?;
        app.call_method1("shown", (session, section, output))
    })
    .await
}

#[pyfunction]
pub(crate) fn mcp_section_status(session: Value, section: Value, jid: Value) -> Task {
    Task::new(move |io| async move {
        let reply = status(&io, &session, section, jid).await;
        close(&io, &session, reply).await
    })
}

fn discard(py: Python<'_>, rid: &Value) -> PyResult<()> {
    py.import("mcp_sections")?
        .getattr("HISTORY_ACTIVE")?
        .call_method1("discard", (rid,))?;
    Ok(())
}

#[pyfunction]
fn mcp_stop_gallery(uid: Value, section: Value, rid: Value) -> Task {
    Task::new(move |io| async move {
        let pending = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let row = app.call_method1("history_row", (&uid, &section, &rid))?;
            let active = app.getattr("HISTORY_ACTIVE")?;
            let states = (app.getattr("GALLERY_ACTIVE")?, active.clone());
            let actions = (
                app.getattr("media_source_item")?,
                app.getattr("end_history")?,
                app.getattr("mcp")?.getattr("refused")?,
            );
            let Some(item) =
                mcp_cancel_gallery(uid.bind(py), section.bind(py), &row, states, actions)?
            else {
                return Ok::<_, PyErr>(None);
            };
            let session = session(py, item, &uid)?;
            active.call_method1("add", (&rid,))?;
            Ok(Some((session, row.unbind())))
        })?;
        let Some((session, row)) = pending else {
            return Ok(Python::attach(|py| py.None()));
        };
        let result = async {
            io.wait(|py| session.bind(py).call_method0("ensure"))
                .await?;
            let args = Python::attach(|py| {
                Ok::<_, PyErr>(obj!(py, "job_id" => row.bind(py).get_item("remote_id")?).unbind())
            })?;
            let reply = call(&io, &session, "job_cancel", &args, false).await?;
            Python::attach(|py| {
                let app = py.import("mcp_sections")?;
                mcp_gallery_cancelled(
                    reply.bind(py),
                    rid.bind(py),
                    &app.getattr("end_history")?,
                    &app.getattr("mcp")?.getattr("refused")?,
                )?;
                Ok(py.None())
            })
        }
        .await;
        Python::attach(|py| discard(py, &rid))?;
        close(&io, &session, result).await
    })
}

async fn watch(io: &Io, session: &Value, row: &Value, rid: &Value, item: Value) -> PyResult<()> {
    io.wait(|py| session.bind(py).call_method0("initialize"))
        .await?;
    let (start, args) = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let (start, args) = mcp_watch_action(
            &db(py)?,
            row.bind(py),
            &app.getattr("SPEECH_QUEUE")?,
            &app.getattr("end_history")?,
        )?;
        Ok::<_, PyErr>((start, args.map(Bound::unbind)))
    })?;
    let Some(args) = args else {
        if start {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("start_speech_part", (session, row, item))
            })
            .await?;
        }
        return Ok(());
    };
    let reply = call(io, session, "job_status", &args, true).await?;
    let done = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let job = reply.bind(py).call_method1("get", ("structuredContent",))?;
        mcp_record_state(
            &db(py)?,
            rid.bind(py),
            &job,
            &app.getattr("ACTIVE")?,
            &app.getattr("end_history")?,
        )
    })?;
    if done {
        let reply = call(io, session, "job_result", &args, true).await?;
        let output = Python::attach(|py| {
            if let Some(output) = mcp_job_result(reply.bind(py).cast()?)? {
                return Ok::<_, PyErr>(Some(output.unbind()));
            }
            py.import("mcp_sections")?.call_method1(
                "end_history",
                (rid, "failed", "MCP не вернул результат задания"),
            )?;
            Ok(None)
        })?;
        if let Some(output) = output {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("_publish_history", (session, row, output))
            })
            .await?;
        }
    }
    Ok(())
}

async fn refresh(io: &Io, row: &Value, rid: &Value) -> PyResult<Value> {
    let source = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let checks = (
            app.getattr("mcp")?,
            app.getattr("mcp_sources")?.getattr("stamp")?,
            app.getattr("access")?.getattr("tool_allowed")?,
            app.getattr("HTTPException")?,
        );
        let finish = (app.getattr("stop_user")?, app.getattr("end_history")?);
        let source = mcp_history_target(
            &db(py)?,
            row.bind(py),
            &app.getattr("clock")?.getattr("NOW")?,
            app.getattr("HISTORY_MAX_WAIT")?.extract()?,
            checks,
            finish,
        )?;
        source
            .map(|item| {
                let uid = row.bind(py).get_item("user_id")?.unbind();
                Ok::<_, PyErr>((session(py, item.clone(), &uid)?, item.unbind()))
            })
            .transpose()
    })?;
    let Some((session, item)) = source else {
        return Ok(Python::attach(|py| py.None()));
    };
    let result = watch(io, &session, row, rid, item).await;
    let handled = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        match result {
            Err(e) if e.matches(py, &app.getattr("HTTPException")?)? => {
                mcp_watch_failure(
                    e.value(py).as_any(),
                    rid.bind(py),
                    &app.getattr("end_history")?,
                )?;
            }
            Err(e) if !e.is_instance_of::<PyTimeoutError>(py) => return Err(e),
            _ => {}
        }
        Ok(py.None())
    });
    close(io, &session, handled).await
}

#[pyfunction]
fn mcp_refresh_record(row: Value) -> Task {
    Task::new(move |io| async move {
        let rid = Python::attach(|py| {
            let rid = row.bind(py).get_item("id")?;
            let active = py.import("mcp_sections")?.getattr("HISTORY_ACTIVE")?;
            if active.contains(&rid)? {
                return Ok::<_, PyErr>(None);
            }
            active.call_method1("add", (&rid,))?;
            Ok(Some(rid.unbind()))
        })?;
        let Some(rid) = rid else {
            return Ok(Python::attach(|py| py.None()));
        };
        let reply = refresh(&io, &row, &rid).await;
        Python::attach(|py| discard(py, &rid))?;
        reply
    })
}

#[pyfunction]
fn mcp_save_result(session: Value, section: String, rid: Value, result: Value) -> Task {
    Task::new(move |io| async move {
        let output = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("shown", (&session, &section, &result))
            })
            .await?;
        let (uid, data, plan, tool, previous, mut downloads) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let uid = session.getattr(py, "uid")?;
            app.getattr("operations")?.call_method1("check", (&uid,))?;
            let data = result
                .bind(py)
                .call_method1("get", ("structuredContent",))?;
            let ext = app.getattr("media")?.getattr("EXT")?;
            let (plan, tool, previous, downloads) = McpDownloads::plan(
                &db(py)?,
                rid.bind(py),
                section,
                &data,
                output.bind(py),
                ext.cast()?,
                app.getattr("DOWNLOAD_MAX")?.extract()?,
            )?;
            let files = plan.extract::<Vec<(Value, String, Value, Value)>>()?;
            Ok::<_, PyErr>((
                uid,
                data.unbind(),
                files,
                tool.unbind(),
                previous.unbind(),
                downloads,
            ))
        })?;
        for (file, mime, name, aid) in plan {
            let saved = io
                .wait(|py| {
                    let app = py.import("mcp_sections")?;
                    if !aid.is_none(py) {
                        return app.call_method1(
                            "_save_artifact",
                            (&session, &aid, &mime, &name, downloads.remaining),
                        );
                    }
                    let data = downloads.inline(file.bind(py))?;
                    let options = obj!(py, "thumb" => mime.starts_with("image/"));
                    app.getattr("media")?.call_method(
                        "save_async",
                        (&uid, data, &mime, &name),
                        Some(&options),
                    )
                })
                .await;
            Python::attach(|py| {
                let app = py.import("mcp_sections")?;
                match saved {
                    Ok(mid) => downloads.stored(&db(py)?, mid.bind(py), &mime, name.bind(py)),
                    Err(e)
                        if e.is_instance_of::<PyConnectionError>(py)
                            || e.is_instance_of::<PyValueError>(py)
                            || e.matches(py, &app.getattr("HTTPException")?)?
                            || e.matches(py, &app.getattr("media")?.getattr("StorageError")?)?
                            || e.matches(py, &py.import("binascii")?.getattr("Error")?)? =>
                    {
                        downloads.failed(aid.bind(py), &mime, name.bind(py))
                    }
                    Err(e) => Err(e),
                }
            })?;
        }
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            app.getattr("operations")?.call_method1("check", (&uid,))?;
            let types = (
                tool.into_bound(py),
                app.getattr("images")?.getattr("MCP_PHOTO_TOOLS")?,
                app.getattr("VIDEO_TOOLS")?,
            );
            let callbacks = (
                app.getattr("clock")?.getattr("NOW")?,
                app.getattr("_store_translation")?,
                app.getattr("SPEECH_QUEUE")?,
                app.getattr("end_history")?,
            );
            let history = (
                output.into_bound(py).cast_into::<PyDict>()?,
                previous.into_bound(py),
                data.into_bound(py),
            );
            downloads.publish(
                &db(py)?,
                uid.bind(py),
                rid.bind(py),
                history,
                types,
                callbacks,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn mcp_record_result(
    session: Value,
    labels: (Value, Value, Value),
    args: Py<PyDict>,
    result: Value,
    sources: (Value, Value, Value, Value),
    uuid: Value,
) -> Task {
    Task::new(move |io| async move {
        let (section, server, tool) = labels;
        let (rid, immediate) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let handlers = (
                app.getattr("operations")?.getattr("check")?,
                uuid.into_bound(py),
                app.getattr("mcp_sources")?.getattr("stamp")?,
                app.getattr("clock")?.getattr("NOW")?,
                app.getattr("media")?.getattr("alive")?,
            );
            let labels = (
                section.bind(py).clone(),
                server.into_bound(py),
                tool.into_bound(py),
            );
            let settings = (
                app.getattr("VIDEO_TOOLS")?,
                app.getattr("MODEL_ID_MAX")?.extract()?,
            );
            let immediate = sources.3.is_none(py);
            let sources = (
                sources.0.into_bound(py),
                sources.1.into_bound(py),
                sources.2.into_bound(py),
                sources.3.into_bound(py),
            );
            let rid = mcp_begin_history(
                &db(py)?,
                session.bind(py),
                labels,
                args.bind(py),
                sources,
                settings,
                handlers,
            )?;
            Ok::<_, PyErr>((rid.unbind(), immediate))
        })?;
        if immediate {
            let saved = io
                .wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("save_history", (session, section, &rid, result))
                })
                .await;
            if let Err(e) = saved {
                Python::attach(|py| {
                    py.import("mcp_sections")?
                        .call_method1(
                            "end_history",
                            (&rid, "failed", "Не удалось сохранить результат MCP"),
                        )
                        .map(drop)
                })?;
                return Err(e);
            }
        }
        Python::attach(|py| {
            let row = mcp_saved_job(&db(py)?, rid.bind(py))?;
            let view = crate::arguments::history_view(&row, true)?;
            Ok(obj!(py, "history" => view).into_any().unbind())
        })
    })
}

#[pyfunction]
fn mcp_retry_file(
    uid: Value,
    section: Value,
    rid: Value,
    session: Value,
    saved: Py<PyDict>,
    file: Value,
    remaining: i64,
) -> Task {
    Task::new(move |io| async move {
        // Код вызывается внутри operations.bind для конкретной попытки.
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            app.getattr("operations")?.call_method1("check", (&uid,))?;
            app.call_method1("history_row", (&uid, section, &rid))
                .map(drop)
        })?;
        let download = io
            .wait(|py| {
                let file = file.bind(py);
                let args = (
                    session,
                    file.get_item("id")?,
                    file.get_item("mime")?,
                    file.get_item("name")?,
                    remaining,
                );
                py.import("mcp_sections")?
                    .call_method1("_save_artifact", args)
            })
            .await;
        let committed = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let none = py.None().into_bound(py);
            let outcome = match &download {
                Ok(mid) => (mid.bind(py).clone(), none),
                Err(e) if e.matches(py, &app.getattr("HTTPException")?)? => {
                    (none, e.value(py).as_any().clone())
                }
                Err(e)
                    if e.is_instance_of::<PyConnectionError>(py)
                        || e.is_instance_of::<PyValueError>(py)
                        || e.matches(py, &app.getattr("media")?.getattr("StorageError")?)? =>
                {
                    return 0.into_py_any(py);
                }
                Err(e) => return Err(e.clone_ref(py)),
            };
            let check = app.getattr("operations")?.getattr("check")?;
            mcp_retry_commit(
                &db(py)?,
                rid.bind(py),
                uid.bind(py),
                saved.bind(py),
                file.bind(py),
                outcome,
                &check,
            )?
            .into_py_any(py)
        });
        if let (Ok(mid), Err(_)) = (download, &committed) {
            io.wait(|py| py.import("media")?.call_method1("delete_async", (uid, mid)))
                .await?;
        }
        committed
    })
}

#[pyfunction]
fn mcp_end_record<'py>(
    id: &Bound<'py, PyAny>,
    status: &Bound<'py, PyAny>,
    error: &Bound<'py, PyAny>,
) -> PyResult<()> {
    let py = id.py();
    let now = py.import("clock")?.call_method0("NOW")?;
    if crate::mcp_activity::mcp_end_history(
        &py.import("state")?.getattr("DB")?,
        id,
        status,
        error,
        &now,
    )? {
        py.import("transcripts")?
            .call_method1("import_mcp_history", (id,))?;
    }
    Ok(())
}

#[pyfunction]
fn mcp_checked_record<'py>(
    uid: &Bound<'py, PyAny>,
    section: &Bound<'py, PyAny>,
    id: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = id.py();
    let db = py.import("state")?.getattr("DB")?;
    let check = py.import("mcp_sections")?.getattr("section_tools")?;
    let row = crate::source_exchange::mcp_history_record(&db, uid, section, id, &check)?;
    if row.is_none() {
        return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
            "refused",
            ("Запись истории MCP недоступна", "not_found", 404),
        )?));
    }
    Ok(row)
}

#[pyfunction]
fn mcp_publish_record(session: Value, row: Value, response: Value) -> Task {
    Task::new(move |io| async move {
        let target = Python::attach(|py| -> PyResult<_> {
            let row = row.bind(py);
            let uid = row.get_item("user_id")?;
            let id = row.get_item("id")?;
            py.import("operations")?.call_method1("check", (uid,))?;
            if crate::mcp_activity::mcp_history_exists(&py.import("state")?.getattr("DB")?, &id)?
                .is_truthy()?
            {
                return Ok(Some((row.get_item("section")?.unbind(), id.unbind())));
            }
            Ok(None)
        })?;
        if let Some((section, id)) = target {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("save_history", (session, section, id, response))
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn mcp_drop_gallery_file(row: Value, files: (Value, Value, Value)) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("mcp_sections")?;
            let uid = row.bind(py).get_item("user_id")?.extract()?;
            let refs = (
                files.0.into_bound(py),
                files.1.into_bound(py),
                files.2.into_bound(py),
            );
            let active = (
                app.getattr("GALLERY_ACTIVE")?,
                app.getattr("HISTORY_ACTIVE")?,
            );
            let ids = crate::mcp_task_flow::mcp_delete_gallery(
                &py.import("state")?.getattr("DB")?,
                row.bind(py),
                refs,
                active,
                &app.getattr("HTTPException")?,
            )?;
            let release = super::transfers::mcp_release_media(uid, ids.into_any().unbind());
            py.import("studio_native")?
                .call_method1("execute", (release,))
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_end_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_checked_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_publish_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_drop_gallery_file, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_record_result, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_file, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_status, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_stop_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_refresh_record, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_save_result, m)?)
}
