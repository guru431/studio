//! Повторная сверка контракта, открытие и завершение сессии MCP.
//! Таймер действует до конца чтения ответа. К моменту проверки сети
//! и отправки уже известны актуальные настройки защиты и заголовки.
use super::{Io, Reply, Task, Value, close};
use crate::mcp_exchange::{mcp_check_tools, mcp_valid_catalog};
use crate::mcp_invocation::mcp_require_contract;
use crate::mcp_protocol::mcp_contract_required;
use crate::mcp_registry::mcp_install_offers;
use crate::mcp_session_state::{mcp_discovery_plan, mcp_review_catalog, mcp_start_request};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyRecursionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

type Policy = (Value, Value, Value);
type Call = (String, bool, Value);

fn refused(py: Python<'_>, message: &str, code: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("mcp_client")?
            .call_method1("refused", (message, code))?,
    ))
}

#[pyfunction]
fn tools_in_time(_timer: Value, session: Value, review: bool) -> Task {
    Task::new(move |io| async move {
        let tools = io.wait(|py| session.bind(py).call_method0("tools")).await?;
        if review {
            Python::attach(|py| {
                py.import("mcp_catalog_policy")?
                    .call_method1("inventory", (tools,))
                    .map(Bound::unbind)
            })
        } else {
            Ok(tools)
        }
    })
}

async fn timed_tools(io: &Io, session: &Value, review: bool) -> Reply {
    io.wait(|py| {
        let timeout = py.import("mcp_sources")?.getattr("LIST_SEC")?;
        let timer = py.import("asyncio")?.call_method1("timeout", (timeout,))?;
        py.import("studio_native")?.call_method1(
            "within",
            (timer, wrap_pyfunction!(tools_in_time, py)?, session, review),
        )
    })
    .await
}

async fn confirm(
    io: &Io,
    session: &Value,
    name: Value,
    offered: Value,
    confirmed: Value,
) -> PyResult<()> {
    let tools = timed_tools(io, session, false).await;
    Python::attach(|py| {
        let tools = match tools {
            Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                return Err(refused(
                    py,
                    "MCP не подтвердил текущий контракт инструмента",
                    "catalog_changed",
                )?);
            }
            other => other?,
        };
        mcp_require_contract(
            &session.bind(py).getattr("sid")?,
            tools.bind(py),
            name.bind(py),
            offered.bind(py),
            confirmed.bind(py),
            &py.import("mcp_catalog_policy")?.getattr("rule")?,
            &py.import("mcp_client")?.getattr("refused")?,
        )
    })
}

#[pyfunction]
fn read_rpc(response: Value, session: Value, call: Option<Call>) -> Task {
    Task::new(move |io| async move {
        let Some((method, notify, maximum)) = call else {
            return Ok(Python::attach(|py| py.None()));
        };
        let pending = Python::attach(|py| -> PyResult<_> {
            let client = py.import("mcp_client")?;
            let refused = client.getattr("refused")?;
            let limits = (maximum, client.getattr("RPC_DEPTH_MAX")?);
            let reply = session
                .bind(py)
                .call_method1("response", (method, &response, notify, limits, &refused))?;
            if reply.is_none() {
                return Ok(None);
            }
            let bytes = response
                .bind(py)
                .call_method0("aiter_bytes")?
                .call_method0("__aiter__")?;
            let op = reply.call_method1("read", (session, bytes, refused))?;
            Ok(Some(op.unbind()))
        })?;
        match pending {
            None => Ok(Python::attach(|py| PyDict::new(py).into_any().unbind())),
            Some(op) => {
                io.wait(|py| py.import("studio_native")?.call_method1("execute", (op,)))
                    .await
            }
        }
    })
}

#[pyfunction]
fn send_rpc(
    _timer: Value,
    session: Value,
    timeout: Value,
    post: Option<(Value, Value, Call)>,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let client = py.import("mcp_client")?;
            let session = session.bind(py);
            let conn = client.call_method(
                "SimpleNamespace",
                (),
                Some(&obj!(py, "id"=>session.getattr("sid")?)),
            )?;
            let options = obj!(py, "timeout"=>timeout, "keyless"=>true);
            let (method, call) = if let Some((headers, payload, call)) = post {
                options.set_item("headers", headers)?;
                options.set_item("json", payload)?;
                ("POST", Some(call))
            } else {
                options.set_item("headers", session.call_method0("headers")?)?;
                ("DELETE", None)
            };
            let stream = py.import("upstream")?.call_method(
                "stream",
                (conn, method, session.getattr("url")?),
                Some(&options),
            )?;
            py.import("studio_native")?.call_method1(
                "within",
                (stream, wrap_pyfunction!(read_rpc, py)?, session, call),
            )
        })
        .await
    })
}

fn exchange_error(error: PyErr, closing: bool) -> Reply {
    Python::attach(|py| {
        let denied = error.matches(py, &py.import("upstream")?.getattr("UpstreamRefused")?)?;
        let failed = denied
            || error.is_instance_of::<PyTimeoutError>(py)
            || error.is_instance_of::<PyValueError>(py)
            || error.matches(py, &py.import("httpx")?.getattr("HTTPError")?)?;
        if closing {
            if failed || error.matches(py, &py.import("mcp_client")?.getattr("HTTPException")?)? {
                return Ok(py.None());
            }
        } else if denied {
            return Err(refused(
                py,
                "Адрес MCP недоступен по правилам разрешённых адресов",
                "mcp",
            )?);
        } else if failed || error.is_instance_of::<PyRecursionError>(py) {
            return Err(refused(
                py,
                "MCP недоступен или вернул неверный ответ",
                "mcp",
            )?);
        }
        Err(error)
    })
}

#[pyfunction]
fn mcp_rpc(
    session: Value,
    method: String,
    params: Value,
    notification: bool,
    maximum: Value,
    timeout: Value,
    policy: Policy,
) -> Task {
    Task::new(move |io| async move {
        let (offered, confirmed, on_call) = policy;
        let name = Python::attach(|py| -> PyResult<_> {
            let rule = py.import("mcp_catalog_policy")?.getattr("rule")?;
            if mcp_contract_required(session.bind(py), &method, &rule)? {
                Ok(Some(params.bind(py).get_item("name")?.unbind()))
            } else {
                Ok(None)
            }
        })?;
        if let Some(name) = name {
            confirm(&io, &session, name, offered, confirmed).await?;
        }
        let payload = Python::attach(|py| {
            mcp_start_request(session.bind(py), &method, params.bind(py), notification)
                .map(Bound::unbind)
        })?;
        io.wait(|py| {
            let check = py.import("mcp_client")?.getattr("require_destination")?;
            let headers = session
                .bind(py)
                .call_method1("checked_headers", (check, on_call))?;
            let timer = py.import("asyncio")?.call_method1("timeout", (&timeout,))?;
            let post = (headers, payload, (method, notification, maximum));
            py.import("studio_native")?.call_method1(
                "within",
                (
                    timer,
                    wrap_pyfunction!(send_rpc, py)?,
                    &session,
                    timeout,
                    post,
                ),
            )
        })
        .await
        .or_else(|err| exchange_error(err, false))
    })
}

#[pyfunction]
fn mcp_disconnect(session: Value) -> Task {
    Task::new(move |io| async move {
        if !Python::attach(|py| session.bind(py).getattr("session")?.is_truthy())? {
            return Ok(Python::attach(|py| py.None()));
        }
        io.wait(|py| {
            let session = session.bind(py);
            py.import("mcp_client")?
                .call_method1("require_destination", (session.getattr("url")?,))?;
            let timer = py.import("asyncio")?.call_method1("timeout", (5,))?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    timer,
                    wrap_pyfunction!(send_rpc, py)?,
                    session,
                    5,
                    py.None(),
                ),
            )
        })
        .await
        .or_else(|err| exchange_error(err, true))
    })
}

fn session_for(py: Python<'_>, uid: &Value, sid: &Value, actor: &Value, own: bool) -> Reply {
    let mcp = py.import("mcp_client")?;
    let lookup = if own {
        Some(obj!(py, "own"=>true))
    } else {
        None
    };
    let item = mcp.call_method("row", (uid, sid), lookup.as_ref())?;
    let options = obj!(py,"uid"=>actor);
    if own {
        options.set_item("disabled_ok", true)?;
    }
    mcp.call_method("Session", (item,), Some(&options))
        .map(Bound::unbind)
}

#[pyfunction]
fn mcp_probe(uid: Value, sid: Value, actor: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| {
            let s = session_for(
                py,
                &uid,
                &sid,
                if actor.is_none(py) { &uid } else { &actor },
                true,
            )?;
            py.import("mcp_sources")?.call_method1("forget", (sid,))?;
            Ok::<_, PyErr>(s)
        })?;
        let result = io
            .wait(|py| session.bind(py).call_method0("tools"))
            .await
            .and_then(|tools| {
                Python::attach(|py| Ok(mcp_check_tools(tools.bind(py))?.into_any().unbind()))
            });
        close(&io, &session, result).await
    })
}

#[pyfunction]
fn mcp_review_source(sid: Value, actor: Value, expected: Value, recheck: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| session_for(py, &py.None(), &sid, &actor, true))?;
        let catalog = timed_tools(&io, &session, true).await.or_else(|err| {
            Python::attach(|py| {
                if err.is_instance_of::<PyTimeoutError>(py)
                    || err.is_instance_of::<PyValueError>(py)
                    || err.is_instance_of::<PyRecursionError>(py)
                {
                    return Err(refused(
                        py,
                        "Не удалось прочитать каталог инструментов MCP",
                        "catalog_changed",
                    )?);
                }
                Err(err)
            })
        });
        let catalog = close(&io, &session, catalog).await?;
        Python::attach(|py| {
            recheck.call0(py)?;
            let result = mcp_review_catalog(
                session.bind(py),
                catalog.bind(py),
                expected.bind(py),
                py.import("mcp_catalog_policy")?.as_any(),
                py.import("mcp_sources")?.as_any(),
                &py.import("mcp_client")?.getattr("refused")?,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn mcp_fetch_prompt(uid: Value, sid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| session_for(py, &uid, &sid, &uid, false))?;
        let text = io
            .wait(|py| {
                let body = body.bind(py);
                session.bind(py).call_method1(
                    "prompt",
                    (body.getattr("name")?, body.getattr("arguments")?),
                )
            })
            .await;
        let text = close(&io, &session, text).await?;
        Python::attach(|py| Ok(obj!(py, "text"=>text).into_any().unbind()))
    })
}

#[pyfunction]
fn mcp_usable_catalog(session: Value, timeout: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("mcp_sources")?
                    .call_method1("catalog", (session, timeout))
            })
            .await;
        Python::attach(|py| match result {
            Err(e) if e.matches(py, &py.import("mcp_client")?.getattr("HTTPException")?)? => {
                Ok(e.value(py).getattr("detail")?.get_item("message")?.unbind())
            }
            Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                "MCP не ответил вовремя".into_py_any(py)
            }
            Ok(found) if !mcp_valid_catalog(&found.bind(py).getattr("tools")?)? => {
                "MCP вернул неверное описание инструмента".into_py_any(py)
            }
            other => other,
        })
    })
}

fn plan<'py>(
    py: Python<'py>,
    task: &Obj<'py>,
    chat: &Obj<'py>,
    web: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let client = py.import("mcp_client")?;
    let sources = py.import("mcp_sources")?;
    let limits = (
        client.getattr("MAX_TOOLS")?,
        client.getattr("LOCAL_DESCRIPTION_MAX")?.extract()?,
        client.getattr("DESCRIPTION_MAX")?.extract()?,
        client.getattr("SERVER_PART")?.extract()?,
        client.getattr("CALL_MAX")?.extract()?,
    );
    let lookups = (
        py.import("profiles")?.getattr("max_tools")?,
        py.import("sections")?.getattr("is_local")?,
        py.import("cleaner_route")?.getattr("web_allowed")?,
        client.getattr("servers")?,
    );
    let setup = (
        client.getattr("Session")?,
        sources.getattr("tool_state")?,
        client.getattr("UPLOAD")?,
    );
    let periods = (
        client.getattr("DISCOVER_SEC")?,
        sources.getattr("DEFAULT_WAIT_SEC")?,
    );
    mcp_discovery_plan(task, chat, web, limits, lookups, setup, periods)
}

#[pyfunction]
fn mcp_discover(task: Value, chat: Value, web: Value) -> Task {
    Task::new(move |io| async move {
        let Some(plan) = Python::attach(|py| {
            plan(py, task.bind(py), chat.bind(py), web.bind(py)).map(|p| p.map(Bound::unbind))
        })?
        else {
            return Ok(Python::attach(|py| py.None()));
        };
        let found = io
            .wait(|py| {
                let requests = plan.bind(py).get_item(1)?;
                let pending = PyTuple::new(py, requests.extract::<Vec<Obj<'_>>>()?)?;
                py.import("asyncio")?.call_method1("gather", pending)
            })
            .await?;
        Python::attach(|py| {
            let client = py.import("mcp_client")?;
            let hints = client.call_method0("_hint_settings")?.extract()?;
            let handlers = (
                py.import("access")?.getattr("tool_allowed")?,
                hints,
                client.getattr("MAX_TOOLS")?.extract()?,
                client.getattr("TRIMMED")?,
            );
            let plan = plan.bind(py);
            mcp_install_offers(
                &py.import("state")?.getattr("DB")?,
                task.bind(py),
                &plan.get_item(0)?,
                found.bind(py),
                plan.get_item(2)?.extract()?,
                plan.get_item(3)?.extract()?,
                handlers,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn web_query(_timer: Value, task: Value, name: Value, query: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let params = obj!(py, "query"=>query);
            let text = crate::agent_json::json_encode(&params, false, true, false, None, None)?;
            task.bind(py)
                .call_method("call", (name, text), Some(&obj!(py,"unified_search"=>true)))
        })
        .await
    })
}

#[pyfunction]
fn mcp_web_search(task: Value, query: Value) -> Task {
    Task::new(move |io| async move {
        let name = Python::attach(|py| task.getattr(py, "web_search_name"))?;
        if Python::attach(|py| name.is_none(py)) {
            return Ok(Python::attach(|py| py.None()));
        }
        let step = io
            .wait(|py| {
                let timer = py.import("asyncio")?.call_method1("timeout", (8,))?;
                py.import("studio_native")?.call_method1(
                    "within",
                    (timer, wrap_pyfunction!(web_query, py)?, task, name, query),
                )
            })
            .await?;
        Python::attach(|py| step.call_method1(py, "get", ("structured",)))
    })
}

#[pyfunction]
fn mcp_session_tools(session: Value, maximum: usize) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                session.setattr(py, "trimmed", false)?;
                session.bind(py).call_method1("_pages", ("tools", maximum))
            })
            .await?;
        Python::attach(|py| {
            let result = result.bind(py);
            session.setattr(py, "trimmed", result.get_item(1)?)?;
            session.call_method1(py, "_observe_tools", (result.get_item(0)?,))
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_web_search, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_session_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_probe, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_review_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_fetch_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_rpc, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_disconnect, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_usable_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_discover, m)?)
}
