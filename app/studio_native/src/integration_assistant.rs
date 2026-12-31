//! Метаданные модели, согласование сеанса и получение результата llm_ask.
use super::close;
use crate::async_task::{Io, Task, Value};
use crate::mcp_chat_service::{mcp_chat_confirm, mcp_chat_model_check, mcp_chat_window_item};
use crate::mcp_job_watch::McpJob;
use crate::mcp_protocol::mcp_initialize;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn mcp_handshake(session: Value, protocol: String, refused: Value) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                session
                    .bind(py)
                    .call_method1("rpc", ("initialize", mcp_initialize(py, &protocol)?))
            })
            .await?;
        Python::attach(|py| session.call_method1(py, "negotiate", (reply, protocol, refused)))?;
        let sent = io
            .wait(|py| {
                session.bind(py).call_method(
                    "rpc",
                    ("notifications/initialized",),
                    Some(&obj!(py,"notification"=>true)),
                )
            })
            .await;
        Python::attach(|py| {
            if let Err(e) = sent {
                if e.matches(py, &py.import("mcp_client")?.getattr("HTTPException")?)? {
                    // Без подтверждения следующему ensure нужно начать заново.
                    session.bind(py).setattr("version", py.None())?;
                }
                return Err(e);
            }
            Ok(py.None())
        })
    })
}

enum Lookup {
    Window(Value),
    Source,
    Check(Value, bool),
}

impl Lookup {
    fn missing(&self, py: Python<'_>) -> PyResult<Value> {
        if matches!(self, Self::Source) {
            (py.None(), py.None()).into_py_any(py)
        } else {
            Ok(py.None())
        }
    }

    fn item(&self, py: Python<'_>, uid: &Value, sid: &Value) -> PyResult<Option<Value>> {
        let app = py.import("mcp_sections")?;
        let mcp = app.getattr("mcp")?;
        let forced = || {
            app.getattr("cleaner_route")?
                .call_method0("forced")?
                .is_truthy()
        };
        match self {
            Self::Window(_) => {
                let allowed = app.getattr("access")?.getattr("tool_allowed")?;
                Ok(mcp_chat_window_item(
                    uid.bind(py),
                    sid.bind(py),
                    forced()?,
                    &allowed,
                    &mcp.getattr("row")?,
                )?
                .map(Bound::unbind))
            }
            Self::Source => {
                if sid.is_none(py) || forced()? {
                    return Ok(None);
                }
                let item = mcp.call_method1("row", (uid, sid))?;
                Ok(item
                    .get_item("enabled")?
                    .is_truthy()?
                    .then(|| item.unbind()))
            }
            Self::Check(model, _) => {
                app.call_method0("require_chat_policy")?;
                let item = mcp.call_method1("row", (uid, sid))?;
                if !item.get_item("enabled")?.is_truthy()? || !model.is_truthy(py)? {
                    return Err(PyErr::from_value(mcp.call_method1(
                        "refused",
                        ("Выберите модель сервера MCP", "invalid", 422),
                    )?));
                }
                Ok(Some(item.unbind()))
            }
        }
    }

    async fn lookup(
        &self,
        io: &Io,
        uid: &Value,
        sid: &Value,
        item: &Value,
        session: &Value,
    ) -> PyResult<Value> {
        let models = || {
            io.wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("chat_models", (session, uid))
            })
        };
        if let Self::Check(model, attachments) = self {
            let result = models().await?;
            return Python::attach(|py| {
                let (choices, tool) = result.bind(py).extract()?;
                let refused = py.import("mcp_client")?.getattr("refused")?;
                mcp_chat_model_check(model.bind(py), &choices, &tool, *attachments, &refused)?;
                (item, tool).into_py_any(py)
            });
        }
        let found = io
            .wait(|py| {
                let timeout = py.import("mcp_sections")?.getattr("DISCOVERY_TIMEOUT")?;
                py.import("mcp_sources")?
                    .call_method1("catalog", (session, timeout))
            })
            .await?;
        if let Self::Window(model) = self {
            if !Python::attach(|py| found.bind(py).getattr("chat_windows")?.contains(model))? {
                models().await?;
            }
            return Python::attach(|py| {
                found
                    .bind(py)
                    .getattr("chat_windows")?
                    .call_method1("get", (model,))
                    .map(Bound::unbind)
            });
        }
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let options = obj!(py, "uid"=>uid,"sid"=>sid,"item"=>item);
            let offered = app.call_method(
                "supported",
                ("chat", found.getattr(py, "tools")?),
                Some(&options),
            )?;
            (item, offered.try_iter()?.next().transpose()?).into_py_any(py)
        })
    }

    fn run(self, uid: Value, sid: Value) -> Task {
        Task::new(move |io| async move {
            let reply = async {
                let Some(item) = Python::attach(|py| self.item(py, &uid, &sid))? else {
                    return Python::attach(|py| self.missing(py));
                };
                let session = Python::attach(|py| {
                    py.import("mcp_client")?
                        .call_method("Session", (&item,), Some(&obj!(py,"uid"=>&uid)))
                        .map(Bound::unbind)
                })?;
                let result = self.lookup(&io, &uid, &sid, &item, &session).await;
                close(&io, &session, result).await
            }
            .await;
            Python::attach(|py| match reply {
                Err(e)
                    if !matches!(self, Self::Check(..))
                        && (e.is_instance_of::<PyTimeoutError>(py)
                            || e.matches(
                                py,
                                &py.import("mcp_client")?.getattr("HTTPException")?,
                            )?) =>
                {
                    self.missing(py)
                }
                other => other,
            })
        })
    }
}

#[pyfunction]
fn mcp_lookup_window(uid: Value, sid: Value, model: Value) -> Task {
    Lookup::Window(model).run(uid, sid)
}

#[pyfunction]
fn mcp_lookup_source(uid: Value, sid: Value) -> Task {
    Lookup::Source.run(uid, sid)
}

#[pyfunction]
fn mcp_require_model(uid: Value, sid: Value, model: Value, attachments: bool) -> Task {
    Lookup::Check(model, attachments).run(uid, sid)
}

async fn finish(io: &Io, session: &Value, job: &Py<McpJob>) -> PyResult<Value> {
    let mut value = Python::attach(|py| py.None());
    loop {
        let (action, answer) = Python::attach(|py| {
            let mut state = job.try_borrow_mut(py)?;
            let (action, answer) = state.step(session.bind(py), value.bind(py))?;
            Ok::<_, PyErr>((action.map(Bound::unbind), answer.map(Bound::unbind)))
        })?;
        let Some(action) = action else {
            return Ok(answer.unwrap_or_else(|| Python::attach(|py| py.None())));
        };
        value = io.wait(|py| Ok(action.into_bound(py))).await?;
    }
}

#[pyfunction]
fn mcp_wait_job(session: Value, job: Py<McpJob>) -> Task {
    Task::new(move |io| async move { finish(&io, &session, &job).await })
}

#[pyfunction]
fn mcp_run_chat(
    session: Value,
    uid: Value,
    sid: Value,
    item: Value,
    target: Value,
    query: Value,
    accepted: Value,
) -> Task {
    Task::new(move |io| async move {
        let request = async {
            io.wait(|py| session.bind(py).call_method0("initialize"))
                .await?;
            let reply = io
                .wait(|py| {
                    let app = py.import("mcp_sections")?;
                    let checks = (
                        app.getattr("require_chat_policy")?,
                        app.getattr("mcp")?,
                        app.getattr("access")?.getattr("tool_allowed")?,
                    );
                    mcp_chat_confirm(uid.bind(py), sid.bind(py), item.bind(py), checks)?;
                    app.call_method1("call", (&session, "llm_ask", query))
                })
                .await?;
            let job = Python::attach(|py| {
                let max = py
                    .import("mcp_sections")?
                    .getattr("RESULT_MAX")?
                    .extract()?;
                Py::new(
                    py,
                    McpJob::chat(reply.bind(py).cast()?, accepted.bind(py), max)?,
                )
            })?;
            let result = finish(&io, &session, &job).await;
            if let Err(e) = &result {
                let cancelled = Python::attach(|py| {
                    e.value(py)
                        .is_instance(&py.import("asyncio")?.getattr("CancelledError")?)
                })?;
                if cancelled {
                    io.wait(|py| {
                        py.import("mcp_sections")?
                            .call_method1("_cancel_chat", (&session, job, target))
                    })
                    .await?;
                }
            }
            result
        }
        .await;
        close(&io, &session, request).await
    })
}

#[pyfunction]
fn mcp_ask_chat(
    py: Python<'_>,
    scope: (Value, Value),
    model: Value,
    messages: Value,
    destination: (Value, Value),
    options: (Py<PyDict>, bool),
    accepted: Value,
) -> PyResult<Task> {
    let (uid, sid) = scope;
    let (target, tool) = destination;
    let app = py.import("mcp_sections")?;
    app.call_method0("require_chat_policy")?;
    let client = app.getattr("mcp")?;
    let item = client.call_method1("row", (&uid, &sid))?;
    let query = crate::mcp_chat_service::mcp_chat_request(
        sid.bind(py),
        &item,
        target.bind(py),
        model.bind(py),
        messages.bind(py).cast()?,
        tool.bind(py).cast()?,
        (options.0.into_bound(py), options.1),
    )?;
    let session = client.call_method("Session", (&item,), Some(&obj!(py, "uid"=>&uid)))?;
    Ok(mcp_run_chat(
        session.unbind(),
        uid,
        sid,
        item.unbind(),
        target,
        query.into_any().unbind(),
        accepted,
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_ask_chat, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_handshake, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_lookup_window, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_lookup_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_model, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_wait_job, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_run_chat, m)?)
}
