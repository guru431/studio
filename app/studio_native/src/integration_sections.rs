//! Пуск задания раздела, медиа, очередные части озвучки и повторная передача.
use crate::async_task::{Io, Task, Value};
use crate::mcp_activity::mcp_retry_budget;
use crate::mcp_exchange::mcp_entry;
use crate::mcp_job_policy::mcp_section_request;
use crate::mcp_job_watch::McpJob;
use crate::mcp_section_media::{mcp_speech_claim, mcp_speech_remote};
use crate::mcp_store::mcp_close_retry;
use crate::mcp_submission::mcp_submit;
use crate::mcp_task_flow::{mcp_photo_origin, mcp_retry_source};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn timeout(py: Python<'_>, e: PyErr, words: &str) -> PyResult<PyErr> {
    if e.is_instance_of::<PyTimeoutError>(py) {
        Ok(PyErr::from_value(
            py.import("mcp_client")?.call_method1("refused", (words,))?,
        ))
    } else {
        Ok(e)
    }
}

async fn listed(io: &Io, session: &Value) -> PyResult<Value> {
    io.wait(|py| {
        py.import("mcp_sections")?
            .call_method1("_listed_tools", (session,))
    })
    .await
}

#[pyfunction]
fn mcp_run_section(section: String, sid: Value, uid: i64, body: Value, stamp: Value) -> Task {
    Task::new(move |io| async move {
        let (session, item, flags, saved) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let names = app.call_method1("section_tools", (&section,))?;
            let mcp = app.getattr("mcp")?;
            let item = mcp.call_method1("row", (uid, &sid))?;
            let identity = (uid.into_bound_py_any(py)?, sid.into_bound(py), item.clone());
            let limits = (
                app.getattr("speeches")?.getattr("LONG_MAX")?.extract()?,
                app.getattr("PARAMS_MAX")?.extract()?,
            );
            let checks = (
                mcp.clone(),
                app.getattr("mcp_sources")?.getattr("stamp")?,
                app.getattr("_check_read_source")?,
                app.getattr("access")?.getattr("tool_allowed")?,
            );
            let long = mcp_section_request(
                &section,
                identity,
                body.bind(py),
                &names,
                stamp.bind(py),
                limits,
                checks,
            )?;
            let session = mcp.call_method("Session", (&item,), Some(&obj!(py,"uid"=>uid)))?;
            Ok::<_, PyErr>((
                session.unbind(),
                item.unbind(),
                (!stamp.is_none(py), long),
                PyList::empty(py).unbind(),
            ))
        })?;
        let job = async {
            Python::attach(|py| {
                let app = py.import("mcp_sections")?;
                let checks = (
                    app.getattr("history_row")?,
                    app.getattr("mcp_sources")?.getattr("stamp")?,
                    app.getattr("mcp")?.getattr("refused")?,
                );
                mcp_photo_origin(session.bind(py), &section, body.bind(py), checks)
            })?;
            let tools = match listed(&io, &session).await {
                Ok(tools) => tools,
                Err(e) => {
                    return Err(Python::attach(|py| {
                        timeout(py, e, "MCP не успел вернуть список инструментов")
                    })?);
                }
            };
            io.wait(|py| {
                let task = mcp_submit(
                    session.clone_ref(py),
                    section,
                    body,
                    item,
                    tools,
                    flags,
                    saved.clone_ref(py),
                );
                py.import("studio_native")?.call_method1("execute", (task,))
            })
            .await
        }
        .await;
        let closed = io.wait(|py| session.bind(py).call_method0("close")).await;
        // К моменту удаления снимков закрываем канал, даже если его закрытие вернуло ошибку.
        io.wait(|py| {
            let release = super::transfers::mcp_release_media(uid, saved.into_any());
            py.import("studio_native")?
                .call_method1("execute", (release,))
        })
        .await?;
        closed?;
        match job {
            Err(e) => Err(Python::attach(|py| {
                timeout(py, e, "MCP не ответил вовремя")
            })?),
            ok => ok,
        }
    })
}

#[pyfunction]
fn mcp_resolve_media(
    session: Value,
    section: String,
    source: Value,
    item: Value,
    uid: Value,
) -> Task {
    Task::new(move |io| async move {
        let found = io
            .wait(|py| {
                let deadline = py.import("mcp_sections")?.getattr("DISCOVERY_TIMEOUT")?;
                py.import("mcp_sources")?
                    .call_method1("catalog", (&session, deadline))
            })
            .await;
        let found = match found {
            Ok(found) => found,
            Err(e) => {
                return Err(Python::attach(|py| {
                    timeout(py, e, "MCP не успел вернуть список инструментов")
                })?);
            }
        };
        let tools = io
            .wait(|py| {
                let args = (&section, &session, found.getattr(py, "tools")?, uid, item);
                py.import("mcp_sections")?
                    .call_method1("tools_for_run", args)
            })
            .await?;
        Python::attach(|py| {
            let artifact = !matches!(section.as_str(), "speech" | "translate");
            let name = source.bind(py).get_item("tool")?;
            let Some(tool) = mcp_entry(tools.bind(py), "name", &name, artifact)? else {
                return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
                    "refused",
                    ("Инструмент недоступен в этом разделе MCP",),
                )?));
            };
            (session, tool, found.getattr(py, "tools")?).into_py_any(py)
        })
    })
}

#[pyfunction]
fn mcp_media_operation(
    uid: Value,
    section: Value,
    source: Value,
    session: Value,
    tool: Value,
    tools: Value,
    args: Value,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("mcp_sections")?;
            let options = obj!(py, "tool"=>&tool,"args"=>&args);
            app.call_method("media_source_item", (&uid, section, source), Some(&options))?;
            app.getattr("operations")?.call_method1("check", (uid,))?;
            session.bind(py).call_method0("ensure")
        })
        .await?;
        let response = io
            .wait(|py| {
                let app = py.import("mcp_sections")?;
                let options =
                    obj!(py, "timeout"=>app.getattr("speech")?.getattr("ASR_TIMEOUT_SEC")?);
                app.call_method(
                    "call",
                    (&session, tool.bind(py).get_item("name")?, args),
                    Some(&options),
                )
            })
            .await?;
        let job = Python::attach(|py| {
            McpJob::media(tool.bind(py), response.bind(py))?
                .map(|job| Py::new(py, job))
                .transpose()
        })?;
        let Some(job) = job else { return Ok(response) };
        let wait = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("_timed_job", (&session, &job))
            })
            .await;
        let error = match wait {
            Ok(reply) => return Ok(reply),
            Err(error) => error,
        };
        let cancelled = Python::attach(|py| {
            error
                .value(py)
                .is_instance(&py.import("asyncio")?.getattr("CancelledError")?)
        })?;
        if cancelled {
            let action = Python::attach(|py| {
                let state = job.try_borrow(py)?;
                Ok::<_, PyErr>(
                    state
                        .cancel(session.bind(py), tools.bind(py))?
                        .map(Bound::unbind),
                )
            })?;
            if let Some(action) = action {
                if let Err(e) = io.wait(|py| Ok(action.into_bound(py))).await {
                    if !Python::attach(|py| super::models::unavailable(py, &e))? {
                        return Err(e);
                    }
                }
            }
        }
        Err(Python::attach(|py| {
            timeout(py, error, "Истекло время ожидания задания MCP")
        })?)
    })
}

#[pyfunction]
fn mcp_submit_speech(session: Value, row: Value, item: Value, args: Value, jobs: bool) -> Task {
    Task::new(move |io| async move {
        let (uid, id, lookup) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let uid = session.getattr(py, "uid")?;
            app.getattr("operations")?.call_method1("check", (&uid,))?;
            let lookup = app
                .getattr("cleaner_route")?
                .call_method0("web_only")?
                .is_truthy()?
                || !app
                    .call_method1("model_selection", (session.getattr(py, "sid")?, "speech"))?
                    .is_none();
            Ok::<_, PyErr>((uid, row.bind(py).get_item("id")?.unbind(), lookup))
        })?;
        let tools = if lookup {
            let tools = listed(&io, &session).await?;
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("tools_for_run", ("speech", &session, tools, &uid, item))
            })
            .await?
        } else {
            Python::attach(|py| py.None())
        };
        let claimed = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let db = app.getattr("state")?.getattr("DB")?;
            let checks = (
                app.getattr("selected_model_argument")?,
                app.getattr("access")?.getattr("tool_allowed")?,
                app.getattr("operations")?.getattr("check")?,
                app.getattr("mcp")?.getattr("refused")?,
            );
            mcp_speech_claim(
                &db,
                session.bind(py),
                row.bind(py),
                args.bind(py),
                tools.bind(py),
                &app.getattr("SPEECH_QUEUE")?,
                checks,
            )
        })?;
        if !claimed {
            return Ok(Python::attach(|py| py.None()));
        }
        let result = io
            .wait(|py| {
                let options = obj!(py,"section_tool"=>true);
                py.import("mcp_sections")?.call_method(
                    "call",
                    (&session, row.bind(py).get_item("tool")?, args),
                    Some(&options),
                )
            })
            .await?;
        let queued = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            app.getattr("operations")?.call_method1("check", (uid,))?;
            let db = app.getattr("state")?.getattr("DB")?;
            mcp_speech_remote(&db, id.bind(py), jobs, result.bind(py).cast()?)
        })?;
        if !queued {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("save_history", (session, "speech", id, result))
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

struct Retry {
    uid: i64,
    section: String,
    id: Value,
    session: Value,
    saved: Py<PyDict>,
}

impl Retry {
    fn history<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        py.import("mcp_sections")?
            .call_method1("history_row", (self.uid, &self.section, &self.id))
    }

    async fn transfer(&self, io: &Io, done: Value, pending: Vec<Value>) -> PyResult<Value> {
        io.wait(|py| self.session.bind(py).call_method0("ensure"))
            .await?;
        let mut remaining = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let db = app.getattr("state")?.getattr("DB")?;
            mcp_retry_budget(
                &db,
                self.uid,
                done.bind(py),
                app.getattr("DOWNLOAD_MAX")?.extract()?,
            )
        })?;
        for file in pending {
            let size = io
                .wait(|py| {
                    let args = (
                        self.uid,
                        &self.section,
                        &self.id,
                        &self.session,
                        &self.saved,
                        file,
                        remaining,
                    );
                    py.import("mcp_sections")?.call_method1("_retry_file", args)
                })
                .await?;
            remaining -= Python::attach(|py| size.extract::<i64>(py))?;
        }
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let db = app.getattr("state")?.getattr("DB")?;
            mcp_close_retry(&db, self.id.bind(py), self.saved.bind(py))?;
            crate::arguments::history_view(&self.history(py)?, true)
                .map(|view| view.into_any().unbind())
        })
    }
}

#[pyfunction]
fn mcp_retry_files(uid: i64, section: String, id: Value) -> Task {
    Task::new(move |io| async move {
        let (retry, done, pending, active) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let mcp = app.getattr("mcp")?;
            let row = app.call_method1("history_row", (uid, &section, &id))?;
            let active = app.getattr("HISTORY_ACTIVE")?;
            let (saved, done, pending, item) = mcp_retry_source(
                &uid.into_bound_py_any(py)?,
                &section,
                &row,
                &active,
                &app.getattr("media_source_item")?,
                &mcp.getattr("refused")?,
            )?;
            let session = mcp.call_method("Session", (item,), Some(&obj!(py,"uid"=>uid)))?;
            let saved = saved.cast_into::<PyDict>()?.unbind();
            let pending = pending.extract::<Vec<Value>>()?;
            active.call_method1("add", (&id,))?;
            let retry = Retry {
                uid,
                section,
                id,
                session: session.unbind(),
                saved,
            };
            Ok::<_, PyErr>((retry, done.into_any().unbind(), pending, active.unbind()))
        })?;
        let result = retry.transfer(&io, done, pending).await;
        Python::attach(|py| active.call_method1(py, "discard", (&retry.id,)))?;
        super::close(&io, &retry.session, result).await
    })
}

#[pyfunction]
fn mcp_pin_media<'py>(
    uid: &Obj<'py>,
    section: &Obj<'py>,
    selection: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = uid.py();
    let app = py.import("mcp_sections")?;
    let source = selection.call_method("model_dump", (), Some(&obj!(py,"exclude_none"=>true)))?;
    let item = app.call_method1("media_source_item", (uid, section, &source))?;
    let stamp = app.getattr("mcp_sources")?.getattr("stamp")?;
    let maximum = app.getattr("PARAMS_MAX")?.extract()?;
    if let Some(value) =
        crate::mcp_permissions::mcp_pin_source(source.cast()?, &item, &stamp, maximum)?
    {
        return Ok(value);
    }
    Err(PyErr::from_value(app.getattr("mcp")?.call_method1(
        "refused",
        ("Неверные параметры инструмента MCP", "invalid", 422),
    )?))
}

#[pyfunction]
fn mcp_send_media(
    owner: (Value, Value, Value),
    session: Value,
    tool: Value,
    listed: Value,
    file: (Value, Value, Value),
    values: Value,
) -> Task {
    Task::new(move |io| async move {
        let (uid, section, source) = owner;
        let args = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let params = source
                .bind(py)
                .get_item("arguments")?
                .cast::<PyDict>()?
                .copy()?;
            if values.is_truthy(py)? {
                params.call_method1("update", (values,))?;
            }
            let provided = pyo3::types::PySet::new(py, ["artifact_id"])?;
            let args = app.call_method1("media_arguments", (&section, &tool, params, provided))?;
            app.call_method(
                "media_source_item",
                (&uid, &section, &source),
                Some(&obj!(py,"args"=>&args)),
            )?;
            Ok::<_, PyErr>(args.unbind())
        })?;
        io.wait(|py| session.bind(py).call_method0("ensure"))
            .await?;
        let artifact = io
            .wait(|py| {
                let app = py.import("mcp_sections")?;
                let (data, mime, name) = file;
                let named = app.call_method1("accepts_name", (&listed,))?.is_truthy()?;
                let transfer = app.call_method1("artifact_transfer", (&listed,))?;
                app.call_method(
                    "upload_artifact",
                    (&session, data, mime, named.then_some(name)),
                    Some(&obj!(py,"transfer"=>transfer)),
                )
            })
            .await?;
        io.wait(|py| {
            args.bind(py)
                .set_item("artifact_id", artifact.bind(py).get_item("id")?)?;
            py.import("mcp_sections")?.call_method1(
                "media_result",
                (uid, section, source, session, tool, listed, args),
            )
        })
        .await
    })
}

#[pyfunction]
fn mcp_next_speech(session: Value, row: Value, item: Value) -> Task {
    Task::new(move |io| async move {
        let (id, args, jobs) = Python::attach(|py| -> PyResult<_> {
            py.import("mcp_client")?
                .call_method1("require_destination", (item.bind(py).get_item("url")?,))?;
            let row = row.bind(py);
            let (args, jobs) = crate::mcp_work::mcp_speech_next(&row.get_item("result")?)?;
            Ok((row.get_item("id")?.unbind(), args.unbind(), jobs.unbind()))
        })?;
        let result = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("_submit_bound", (session, row, item, args, jobs))
            })
            .await;
        Python::attach(|py| match result {
            Err(error) if super::models::unavailable(py, &error)? => {
                py.import("mcp_sections")?.call_method1(
                    "end_history",
                    (id, "failed", "Не удалось запустить часть озвучки MCP"),
                )?;
                Ok(py.None())
            }
            other => other,
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_pin_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_send_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_next_speech, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_run_section, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_resolve_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_operation, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_submit_speech, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_files, m)?)?;
    Ok(())
}
