//! Операции над компьютерами и проектами. Видимость и права на изменения
//! проверяются до обращения к каналу, результат проходит повторную проверку в ask.
use crate::{
    agent_commands::agent_project_rows,
    async_task::{Task, Value},
    device_requests::device_cli_install,
    sqlite::Obj,
    workspace::{project_last, project_status, update_status},
    workspace_previews::denied,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn app(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("claude_code")
}
fn links(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("bridge")?.getattr("LINKS")
}
fn transport(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("code_transport")
}

fn shared<'py>(py: Python<'py>, request: &Value, aid: i64) -> PyResult<Obj<'py>> {
    app(py)?.call_method("own_agent", (request, aid), Some(&obj!(py,"shared"=>true)))
}
fn require(py: Python<'_>, request: &Value, aid: i64, capability: &str) -> PyResult<()> {
    let m = app(py)?;
    m.call_method1("own_agent", (request, aid))?;
    m.call_method1("require_capability", (aid, capability))?;
    Ok(())
}

#[pyfunction]
fn workspace_open_device(request: Value, aid: i64, pin: Value) -> Task {
    Task::new(move |io| async move {
        let (agent, op, fields, event) = Python::attach(|py| -> PyResult<_> {
            let agent = shared(py, &request, aid)?;
            let (op, fields, event): (Value, Py<PyDict>, Option<Value>) = app(py)?
                .getattr("REMOTE")?
                .call_method1("open", (&request, &agent, pin))?
                .extract()?;
            Ok((agent.unbind(), op, fields, event))
        })?;
        let result = io
            .wait(|py| {
                transport(py)?.call_method("ask", (&request, aid, op), Some(fields.bind(py)))
            })
            .await;
        Python::attach(|py| {
            let m = app(py)?;
            match result {
                Err(e) => {
                    if event.is_some() && e.is_instance(py, &m.getattr("HTTPException")?) {
                        let code = e.value(py).getattr("detail")?.get_item("code")?;
                        if code.eq("pin")? || code.eq("pin_locked")? {
                            m.call_method1("_event", (request, agent, "pin_fail"))?;
                        }
                    }
                    Err(e)
                }
                Ok(_) => {
                    if let Some(kind) = event {
                        m.call_method1("_event", (request, agent, kind))?;
                    }
                    Ok(py.None())
                }
            }
        })
    })
}

#[pyfunction]
fn workspace_list_projects(request: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let agent = Python::attach(|py| shared(py, &request, aid).map(Bound::unbind))?;
        let response = io
            .wait(|py| {
                let refresh = request
                    .bind(py)
                    .getattr("query_params")?
                    .call_method1("get", ("refresh",))?
                    .eq("true")?;
                transport(py)?.call_method(
                    "ask",
                    (&request, aid, "projects"),
                    Some(&obj!(py,"refresh"=>refresh)),
                )
            })
            .await?;
        Python::attach(|py| {
            let m = app(py)?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()?;
            let items = response.bind(py).call_method1("get", ("items",))?;
            let projects = agent_project_rows(
                &m.getattr("state")?.getattr("DB")?,
                &items,
                agent.bind(py),
                uid,
                m.getattr("project_access")?.getattr("LIVE")?.extract()?,
                &m.getattr("clock")?.getattr("NOW")?,
                (
                    m.getattr("mirror_groups")?.getattr("project_counts")?,
                    m.getattr("PATH_MAX")?.extract()?,
                ),
            )?;
            Ok(projects.into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_project_summary(request: Value, aid: i64, pid: Value) -> Task {
    Task::new(move |io| async move {
        let (options, last): (Py<PyDict>, bool) = Python::attach(|py| {
            transport(py)?.call_method1("project_request", (&request, aid, &pid))?;
            let link = links(py)?.call_method1("get", (aid,))?;
            app(py)?
                .getattr("REMOTE")?
                .call_method1("summary", (link, request.getattr(py, "query_params")?))?
                .extract()
        })?;
        let data = io
            .wait(|py| {
                options.bind(py).set_item("project", &pid)?;
                transport(py)?.call_method(
                    "ask",
                    (&request, aid, "project_summary"),
                    Some(options.bind(py)),
                )
            })
            .await?;
        let result = Python::attach(|py| {
            let size = options.bind(py).as_any().get_item("code_size")?.extract()?;
            project_status(data.bind(py), size).map(Bound::unbind)
        })?;
        if last {
            let listing=io.wait(|py|{
                let fields=obj!(py,"project"=>pid,"refresh"=>options.bind(py).as_any().get_item("refresh")?);
                transport(py)?.call_method("ask",(request,aid,"chats"),Some(&fields))
            }).await?;
            Python::attach(|py| {
                result
                    .bind(py)
                    .update(project_last(listing.bind(py))?.as_mapping())
            })?;
        }
        Ok(result.into_any())
    })
}

#[pyfunction]
fn workspace_project_mcp(
    request: Value,
    aid: i64,
    pid: Value,
    engine: Value,
    config: Option<Value>,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = app(py)?;
            let c = transport(py)?;
            let flags = obj!(py,"owner"=>true,"capability"=>"mcp");
            c.call_method("project_request", (&request, aid, &pid), Some(&flags))?;
            let op = if config.is_some() {
                "mcp_save"
            } else {
                "mcp_get"
            };
            let fields = m.getattr("REMOTE")?.call_method1(
                "mcp",
                (
                    aid,
                    pid,
                    engine,
                    config,
                    m.getattr("bridge")?.getattr("ENGINE_FEATURES")?,
                    m.getattr("require_engine_feature")?,
                ),
            )?;
            c.call_method("ask", (request, aid, op), Some(fields.cast()?))
        })
        .await
    })
}

#[pyfunction]
fn workspace_terminal_request(request: Value, aid: i64, body: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let info = body.is_none();
        let reply = io
            .wait(|py| {
                let m = app(py)?;
                m.getattr("project_access")?
                    .call_method1("owner", (&request, aid))?;
                let Some(frame) = body else {
                    m.getattr("REMOTE")?.call_method1(
                        "terminal",
                        (aid, links(py)?, m.getattr("require_capability")?),
                    )?;
                    return transport(py)?.call_method1("ask", (request, aid, "terminal_info"));
                };
                m.call_method1("require_capability", (aid, "bridge_terminal"))?;
                let frame = frame.bind(py);
                let mode = frame.getattr("action")?;
                let len = frame.getattr("data")?.len()?;
                let start = mode.eq("start")?;
                if (!mode.eq("io")? && len != 0)
                    || (start && frame.getattr("seq")?.is_truthy()?)
                    || len % 4 != 0
                {
                    return Err(denied(
                        &m.getattr("_refuse")?,
                        422,
                        "invalid",
                        "Проверьте параметры терминала",
                    ));
                }
                let options = frame.call_method0("model_dump")?.cast_into::<PyDict>()?;
                options.set_item("passive", !start && len == 0)?;
                transport(py)?.call_method("ask", (request, aid, "terminal_io"), Some(&options))
            })
            .await?;
        if !info {
            return Ok(reply);
        }
        Python::attach(|py| {
            app(py)?
                .getattr("REMOTE")?
                .call_method1(
                    "terminal_links",
                    (reply, py.import("terminal_links")?.getattr("clean")?),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_machine_report(request: Value, aid: i64, op: String) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                if !matches!(op.as_str(), "self_check" | "agent_log" | "computer_info") {
                    return Err(PyValueError::new_err("invalid report"));
                }
                require(py, &request, aid, &op)?;
                transport(py)?.call_method1("ask", (request, aid, &op))
            })
            .await?;
        Python::attach(|py| {
            let clean = py.import("computer_info")?;
            let view = match op.as_str() {
                "self_check" => clean.call_method1("self_check", (result,))?,
                "agent_log" => clean.call_method1("log_lines", (result,))?,
                _ => {
                    let link = links(py)?.call_method1("get", (aid,))?;
                    let ip = if link.is_none() {
                        py.None()
                    } else {
                        link.getattr("ip")?.unbind()
                    };
                    clean.call_method("clean", (result,), Some(&obj!(py,"connection_ip"=>ip)))?
                }
            };
            Ok(view.unbind())
        })
    })
}

#[pyfunction]
fn workspace_install_cli(request: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let m = app(py)?;
                let services = (
                    m.getattr("project_access")?.getattr("owner")?,
                    m.getattr("studio_cli")?.getattr("require")?,
                    m.getattr("_refuse")?,
                );
                device_cli_install(request.bind(py), aid, links(py)?.cast()?, services)?;
                transport(py)?.call_method(
                    "ask",
                    (request, aid, "studio_install"),
                    Some(&obj!(py,"studio_allowed"=>true)),
                )
            })
            .await?;
        Python::attach(|py| {
            app(py)?
                .getattr("REMOTE")?
                .call_method1(
                    "installation",
                    (links(py)?.call_method1("get", (aid,))?, data),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_update_bridge(request: Value, aid: i64, op: String) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| require(py, &request, aid, "agent_update"))?;
        if op == "agent_update" {
            let release = io
                .wait(|py| {
                    let archive = py.import("agents")?.getattr("AGENT_ZIP")?;
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("agent_release")?.getattr("release")?, archive),
                    )
                })
                .await?;
            return io
                .wait(|py| {
                    if release.is_none(py) {
                        return Err(denied(
                            &app(py)?.getattr("_refuse")?,
                            409,
                            "no_agent",
                            "архива моста нет на сервере — требуется выкладка",
                        ));
                    }
                    transport(py)?.call_method(
                        "ask",
                        (request, aid, op),
                        Some(release.bind(py).cast()?),
                    )
                })
                .await;
        }
        let state = io
            .wait(|py| {
                match op.as_str() {
                    "agent_update_cancel" => {
                        app(py)?.call_method1("require_capability", (aid, &op))?;
                    }
                    "agent_update_status" => {}
                    _ => return Err(PyValueError::new_err("invalid update")),
                }
                transport(py)?.call_method1("ask", (request, aid, op))
            })
            .await?;
        Python::attach(|py| Ok(update_status(state.bind(py))?.into_any().unbind()))
    })
}

#[pyfunction]
fn workspace_software(
    request: Value,
    aid: i64,
    refresh: Option<bool>,
    inventory: bool,
    update: Option<(String, Option<String>)>,
) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let m = app(py)?;
                m.call_method1("own_agent", (&request, aid))?;
                if let Some((tool, installation)) = update {
                    let info = py.import("computer_info")?;
                    let known = (info.getattr("SOFTWARE")?, info.getattr("INSTALLATION")?);
                    let options = m.getattr("REMOTE")?.call_method1(
                        "software",
                        (
                            aid,
                            &tool,
                            installation,
                            known,
                            m.getattr("require_capability")?,
                        ),
                    )?;
                    options.set_item("software", tool)?;
                    return transport(py)?.call_method(
                        "ask",
                        (request, aid, "software_update"),
                        Some(options.cast()?),
                    );
                }
                m.call_method1("require_capability", (aid, "software_versions"))?;
                match refresh {
                    Some(refresh) => transport(py)?.call_method(
                        "ask",
                        (request, aid, "software_versions"),
                        Some(&obj!(py,"refresh"=>refresh,"passive"=>!refresh)),
                    ),
                    None => {
                        transport(py)?.call_method1("ask", (request, aid, "software_update_cancel"))
                    }
                }
            })
            .await?;
        Python::attach(|py| {
            py.import("computer_info")?
                .call_method("software", (reply,), Some(&obj!(py,"inventory"=>inventory)))
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_open_device, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_list_projects, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_project_summary, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_project_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_terminal_request, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_machine_report, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_install_cli, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_update_bridge, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_software, m)?)?;
    Ok(())
}
