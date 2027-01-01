//! Операции проекта, Git, лимиты провайдера и удалённый рабочий стол.
use super::uid;
use crate::{
    async_task::{Task, Value},
    device_requests::{device_desktop_input, device_reset_usage},
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn code(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("claude_code")
}
fn transport(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("code_transport")
}
fn link(py: Python<'_>, aid: i64) -> PyResult<Obj<'_>> {
    py.import("bridge")?
        .getattr("LINKS")?
        .call_method1("get", (aid,))
}

#[pyfunction]
fn workspace_project_setup(request: Value, aid: i64, body: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let creating = body.is_some();
        let data=io.wait(|py|{
            py.import("project_access")?.call_method1("owner",(&request,aid))?;
            code(py)?.call_method1("require_capability",(aid,"project_create"))?;
            match body {
                None=>transport(py)?.call_method1("ask",(request,aid,"project_roots")),
                Some(model)=>transport(py)?.call_method("ask",(request,aid,"project_create"),
                    Some(&obj!(py,"root"=>model.getattr(py,"root")?,"name"=>model.getattr(py,"name")?)))
            }
        }).await?;
        Python::attach(|py| {
            let m = code(py)?;
            if creating {
                m.call_method("_BridgeJSON", (data,), Some(&obj!(py,"status_code"=>201)))
            } else {
                m.call_method1("_relay", (data,))
            }
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_git_request(request: Value, aid: i64, pid: Value, op: String, body: Value) -> Task {
    Task::new(move |io| async move {
        let (options, owner) = Python::attach(|py| -> PyResult<_> {
            let m = py.import("code_git")?;
            let remote = m.getattr("REMOTE")?;
            let args = obj!(py,"project"=>&pid);
            let owner = match op.as_str() {
                "worktrees" | "worktree_create" => {
                    transport(py)?.call_method(
                        "project_request",
                        (&request, aid, &pid),
                        Some(&obj!(py,"owner"=>true,"capability"=>"worktrees")),
                    )?;
                    if op == "worktree_create" {
                        args.set_item("query", body.getattr(py, "name")?)?;
                    }
                    None
                }
                "git" => {
                    let agent =
                        transport(py)?.call_method1("project_request", (&request, aid, &pid))?;
                    Some(agent.unbind())
                }
                "git_compare" => {
                    let agent = m.call_method1("own_agent", (&request, aid))?;
                    let path = remote.call_method1(
                        "git_path",
                        (
                            &request,
                            agent,
                            (aid, &pid, body.getattr(py, "path")?),
                            (
                                m.getattr("check_pid")?,
                                m.getattr("check_path")?,
                                m.getattr("require_capability")?,
                            ),
                            m.getattr("BAD_PATH")?,
                        ),
                    )?;
                    args.set_item("path", path)?;
                    None
                }
                _ => return Err(PyValueError::new_err("unknown Git operation")),
            };
            Ok((args.unbind(), owner))
        })?;
        let data = io
            .wait(|py| {
                transport(py)?.call_method("ask", (&request, aid, &op), Some(options.bind(py)))
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("code_git")?;
            let remote = m.getattr("REMOTE")?;
            if op == "git_compare" {
                return remote
                    .call_method1("git_result", (data, m.getattr("_relay")?))
                    .map(Bound::unbind);
            }
            let view = if let Some(agent) = owner {
                remote.call_method1(
                    "git_view",
                    (
                        data,
                        agent.bind(py).get_item("user_id")?,
                        uid(request.bind(py))?,
                        link(py, aid)?,
                    ),
                )?
            } else {
                data.into_bound(py)
            };
            m.call_method1("_relay", (view,)).map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_file_listing(request: Value, aid: i64, pid: Value, body: Value, stats: bool) -> Task {
    Task::new(move |io| async move {
        let path = Python::attach(|py| {
            transport(py)?.call_method1("project_request", (&request, aid, &pid))?;
            let m = py.import("code_files")?;
            let path = body.getattr(py, "path")?;
            if stats {
                m.getattr("_files")?
                    .call_method1("stats_path", (path, link(py, aid)?))
            } else {
                m.call_method1("check_path", (path,))
            }
            .map(Bound::unbind)
        })?;
        let op = if stats { "file_stats" } else { "files" };
        let data = io
            .wait(|py| {
                transport(py)?.call_method(
                    "ask",
                    (request, aid, op),
                    Some(&obj!(py,"project"=>pid,"path"=>&path)),
                )
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("code_files")?;
            if stats {
                m.getattr("_files")?.call_method1("stats", (data, path))
            } else {
                m.call_method1("_relay", (data,))
            }
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_usage_request(
    request: Value,
    aid: i64,
    engine: String,
    refresh: bool,
    model: Value,
) -> Task {
    Task::new(move |io| async move {
        let (options, ignored) = Python::attach(|py| -> PyResult<_> {
            let m = py.import("code_usage")?;
            let c = code(py)?;
            c.call_method1("own_agent", (&request, aid))?;
            let pair = c.getattr("REMOTE")?.call_method1(
                "usage_request",
                (
                    link(py, aid)?,
                    aid,
                    &engine,
                    model,
                    (m.getattr("LINKS")?, m.getattr("MODELS")?),
                    c.getattr("require_engine")?,
                ),
            )?;
            let options = obj!(py,"engine"=>&engine,"refresh"=>refresh);
            options.update(pair.get_item(0)?.cast()?)?;
            Ok((options.unbind(), pair.get_item(1)?.unbind()))
        })?;
        let raw = io
            .wait(|py| {
                code(py)?.call_method("ask", (request, aid, "usage"), Some(options.bind(py)))
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("code_usage")?;
            code(py)?
                .getattr("REMOTE")?
                .call_method1(
                    "usage_view",
                    (
                        raw,
                        m.getattr("Usage")?.getattr("model_validate")?,
                        engine,
                        ignored,
                        m.getattr("LINKS")?,
                    ),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_reset_request(request: Value, aid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                let c = code(py)?;
                let opts = device_reset_usage(
                    request.bind(py),
                    aid,
                    body.bind(py),
                    py.import("bridge")?.getattr("LINKS")?.cast()?,
                    &c,
                )?;
                c.call_method("ask", (request, aid, "usage_reset"), Some(&opts))
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("code_usage")?;
            code(py)?
                .getattr("REMOTE")?
                .call_method1(
                    "usage_reset",
                    (
                        raw,
                        m.getattr("ResetResult")?.getattr("model_validate")?,
                        m.getattr("ValidationError")?,
                    ),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_phone_request(request: Value, aid: i64, op: String, args: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let c = code(py)?;
                c.getattr("REMOTE")?.call_method1(
                    "phone",
                    (
                        &request,
                        aid,
                        &op,
                        &args,
                        (
                            py.import("project_access")?.getattr("owner")?,
                            c.getattr("require_capability")?,
                        ),
                    ),
                )?;
                transport(py)?.call_method("ask", (request, aid, &op), Some(args.bind(py)))
            })
            .await?;
        Python::attach(|py| {
            let c = code(py)?;
            let status = c
                .getattr("REMOTE")?
                .call_method1("phone_status", (op, &data))?;
            c.call_method(
                "_BridgeJSON",
                (data,),
                Some(
                    &obj!(py,"status_code"=>status,"headers"=>obj!(py,"Cache-Control"=>"no-store")),
                ),
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workspace_desktop_call(request: Value, aid: i64, op: String, values: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = py.import("desktop")?;
            let command = m.getattr("REMOTE")?.call_method1(
                "desktop_request",
                (
                    &request,
                    aid,
                    op,
                    &values,
                    (m.getattr("own_agent")?, m.getattr("require_capability")?),
                ),
            )?;
            m.call_method("ask", (request, aid, command), Some(values.bind(py)))
        })
        .await
    })
}

#[pyfunction]
fn workspace_desktop_action(request: Value, aid: i64, op: String, body: Value) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let m = py.import("desktop")?;
                let args = match op.as_str() {
                    "input" => device_desktop_input(
                        request.bind(py),
                        aid,
                        body.bind(py),
                        (
                            m.getattr("own_agent")?,
                            m.getattr("require_capability")?,
                            m.getattr("_refuse")?,
                        ),
                    )?,
                    "frame" => body.bind(py).call_method(
                        "model_dump",
                        (),
                        Some(&obj!(py,"exclude_defaults"=>true)),
                    )?,
                    "clipboard" | "stop" => body.bind(py).call_method0("model_dump")?,
                    "start" | "status" => PyDict::new(py).into_any(),
                    _ => return Err(PyValueError::new_err("unknown desktop operation")),
                };
                m.call_method("call", (&request, aid, &op), Some(args.cast()?))
            })
            .await?;
        Python::attach(|py| {
            let m = py.import("desktop")?;
            let remote = m.getattr("REMOTE")?;
            let reply = match op.as_str() {
                "status" => remote.call_method1("desktop_status", (data,))?,
                "start" => {
                    let opened = remote.call_method1(
                        "desktop_open",
                        (data, m.call_method1("own_agent", (request, aid))?),
                    )?;
                    let result = opened.get_item(0)?;
                    if opened.get_item(1)?.eq(202)? {
                        m.call_method("_BridgeJSON", (result,), Some(&obj!(py,"status_code"=>202)))?
                    } else {
                        result
                    }
                }
                "frame" => {
                    let result = remote.call_method1(
                        "desktop_frame",
                        (
                            data,
                            m.call_method1("own_agent", (request, aid))?,
                            body,
                            m.getattr("IMAGE_MAX")?,
                        ),
                    )?;
                    m.call_method(
                        "_BridgeJSON",
                        (result,),
                        Some(&obj!(py,"headers"=>obj!(py,"Cache-Control"=>"no-store"))),
                    )?
                }
                "clipboard" => {
                    remote.call_method1("desktop_clipboard", (data, m.getattr("CLIPBOARD_MAX")?))?
                }
                _ => m.call_method("Response", (), Some(&obj!(py,"status_code"=>204)))?,
            };
            Ok(reply.unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        workspace_project_setup,
        workspace_git_request,
        workspace_file_listing,
        workspace_usage_request,
        workspace_reset_request,
        workspace_phone_request,
        workspace_desktop_call,
        workspace_desktop_action
    )
}
