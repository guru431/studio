//! Права проекта, вызовы моста и доставка ответов редактора.
use super::{Dict, db, http, uid};
use crate::{
    agent_json::bridge_json_bytes,
    async_task::{Task, Value},
    bridge_access::{bridge_metadata_access, bridge_session_user},
    device_requests::{device_chat_branch, device_chat_start},
    project_records::agent_mark_read,
    sqlite::Obj,
    workspace_chats::{workspace_new_session, workspace_state_query},
    workspace_controls::{
        workspace_identifier, workspace_require_engine, workspace_require_feature,
    },
    workspace_requests::{workspace_project, workspace_response_ready, workspace_stream_user},
    workspace_turns::workspace_engine,
};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

fn transport(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("code_transport")
}
fn chat(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("code_chats")
}
fn access(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("project_access")
}
fn refusal(py: Python<'_>) -> PyResult<Obj<'_>> {
    transport(py)?.getattr("_refuse")
}
fn link(py: Python<'_>, aid: i64) -> PyResult<Obj<'_>> {
    py.import("bridge")?
        .getattr("LINKS")?
        .call_method1("get", (aid,))
}

#[pyfunction]
fn workspace_encode<'py>(content: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let py = content.py();
    match bridge_json_bytes(content) {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyRecursionError>(py) =>
        {
            Err(PyErr::from_value(refusal(py)?.call1((
                502,
                "bridge",
                transport(py)?.getattr("ODD")?,
            ))?))
        }
        result => result,
    }
}

#[pyfunction]
fn workspace_engine_feature(
    py: Python<'_>,
    aid: i64,
    engine: Option<&str>,
    feature: &str,
) -> PyResult<()> {
    workspace_require_feature(&link(py, aid)?, engine, feature, &refusal(py)?)
}

#[pyfunction]
fn workspace_capability(py: Python<'_>, aid: i64, capability: &str) -> PyResult<()> {
    workspace_engine_feature(py, aid, None, capability)
}

#[pyfunction]
fn workspace_enabled_engine(py: Python<'_>, aid: i64, engine: &str) -> PyResult<()> {
    workspace_require_engine(&link(py, aid)?, engine, &refusal(py)?)
}

#[pyfunction]
fn workspace_project_id<'py>(pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    workspace_identifier(pid, true, &refusal(pid.py())?)
}

#[pyfunction]
fn workspace_chat_id<'py>(chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    workspace_identifier(chat, false, &refusal(chat.py())?)
}

#[pyfunction(signature=(request,aid,*,shared=false,pid=None))]
fn workspace_own_agent<'py>(
    request: &Obj<'py>,
    aid: i64,
    shared: bool,
    pid: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    transport(py)?.call_method0("_expire_pdfs")?;
    py.import("code_visualizations")?.call_method0("expire")?;
    let pid = match pid {
        Some(id) if id.is_truthy()? => id,
        _ => request
            .getattr("path_params")?
            .call_method1("get", ("pid",))?,
    };
    access(py)?.call_method(
        "agent",
        (uid(request)?, aid, pid),
        Some(&obj!(py,"shared"=>shared)),
    )
}

#[pyfunction(signature=(request,aid,pid,chat=None,*,edit=false,owner=false,capability=None))]
fn workspace_project_request<'py>(
    request: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    chat: Option<Value>,
    edit: bool,
    owner: bool,
    capability: Option<Value>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let m = transport(py)?;
    let rights = access(py)?;
    let check = if owner {
        rights.getattr("owner")?
    } else {
        m.getattr("own_agent")?
    };
    workspace_project(
        request,
        aid,
        pid,
        chat.unwrap_or_else(|| py.None()).bind(py),
        edit,
        capability.unwrap_or_else(|| py.None()).bind(py),
        (
            check,
            rights.getattr("editable")?,
            m.getattr("require_capability")?,
            m.getattr("_refuse")?,
        ),
    )
}

#[pyfunction]
fn workspace_check_result(request: &Obj<'_>, aid: &Obj<'_>) -> PyResult<()> {
    let m = transport(request.py())?;
    workspace_response_ready(
        request,
        aid,
        (
            m.getattr("own_agent")?,
            m.getattr("_session_open")?,
            m.getattr("_refuse")?,
        ),
    )
}

#[pyfunction(signature=(request,aid,chat=None))]
fn workspace_chat_engine(request: &Obj<'_>, aid: i64, chat: Option<Value>) -> PyResult<String> {
    let py = request.py();
    let m = transport(py)?;
    workspace_engine(
        &db(py)?,
        request,
        aid,
        chat.unwrap_or_else(|| py.None()).bind(py),
        &m.getattr("ACCESS")?,
        (
            m.getattr("own_agent")?,
            py.import("studio_cli")?.getattr("require")?,
            m.getattr("_refuse")?,
        ),
    )
}

#[pyfunction(signature=(digest,while_locked=false))]
fn workspace_session_open(digest: &Obj<'_>, while_locked: bool) -> PyResult<bool> {
    let py = digest.py();
    Ok(bridge_session_user(
        &db(py)?,
        digest,
        &py.import("clock")?.getattr("NOW")?,
        while_locked,
        &py.import("lock_policy")?.getattr("locked")?,
    )?
    .is_some())
}

#[pyfunction(signature=(digest,access,*,studio=false))]
fn workspace_stream_open(digest: &Obj<'_>, access: &Obj<'_>, studio: bool) -> PyResult<bool> {
    let py = digest.py();
    match workspace_stream_user(
        &db(py)?,
        digest,
        access,
        studio,
        &py.import("clock")?.getattr("NOW")?,
        (
            py.import("lock_policy")?.getattr("locked")?,
            py.import("project_access")?.getattr("agent")?,
            py.import("studio_cli")?.getattr("available")?,
        ),
    ) {
        Err(e) if e.is_instance(py, &http(py)?) => Ok(false),
        result => result,
    }
}

#[pyfunction]
fn workspace_metadata_request(request: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = transport(py)?;
            let (op, options) = bridge_metadata_access(
                request.bind(py),
                aid,
                py.import("bridge")?.getattr("LINKS")?.cast()?,
                &m.getattr("check_pid")?,
                &m.getattr("own_agent")?,
            )?;
            options.set_item("quiet", true)?;
            m.call_method("ask", (request, aid, op), Some(&options))
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction(signature=(request,aid,chat,fork=None))]
fn workspace_branch_engine<'py>(
    request: &Obj<'py>,
    aid: i64,
    chat: &Obj<'py>,
    fork: Option<Value>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let m = py.import("code_chats")?;
    device_chat_branch(
        request,
        aid,
        chat,
        &py.import("bridge")?.getattr("ENGINE_FEATURES")?,
        fork.unwrap_or_else(|| py.None()).bind(py),
        (
            m.getattr("require_capability")?,
            m.getattr("chat_engine")?,
            access(py)?.getattr("owner")?,
            m.getattr("require_engine_feature")?,
            m.getattr("_refuse")?,
        ),
    )
}

#[pyfunction(signature=(request,aid,pid,chat=None))]
fn workspace_starting_chat<'py>(
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    chat: Option<Value>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let m = py.import("code_chats")?;
    device_chat_start(
        request,
        aid,
        pid,
        chat.unwrap_or_else(|| py.None()).bind(py),
        (
            py.import("operations")?.getattr("check")?,
            m.getattr("own_agent")?,
            access(py)?.getattr("editable")?,
            m.getattr("_refuse")?,
            m.getattr("require_capability")?,
        ),
    )
}

#[pyfunction]
fn workspace_create_chat<'py>(request: &Obj<'py>, aid: i64, pid: Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let m = chat(py)?;
    let agent = workspace_starting_chat(request, aid, &pid, None)?;
    workspace_new_session(
        &db(py)?,
        request,
        &agent,
        (aid, pid),
        (
            m.getattr("NEW_CHATS")?.cast_into()?,
            m.getattr("NEW_CHATS_PER_MIN")?.extract()?,
            m.getattr("TOO_MANY")?.extract()?,
        ),
        (
            py.import("bridge")?.getattr("LINKS")?.cast_into()?,
            m.getattr("chat_engine")?,
            m.getattr("require_engine")?,
            m.getattr("_refuse")?,
        ),
        (
            py.import("uuid")?.getattr("uuid4")?,
            py.import("clock")?.getattr("NOW")?,
            m.getattr("_event")?,
        ),
    )
}

#[pyfunction]
fn workspace_seen_request(
    request: Value,
    aid: i64,
    pid: Value,
    chat_id: Option<Value>,
    body: Value,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let check = transport(py)?.getattr("project_request")?;
            if let Some(id) = &chat_id {
                check.call1((&request, aid, &pid, id))?;
            } else {
                check.call1((&request, aid, &pid))?;
            }
            chat(py)?.call_method1("agent_access", (aid, &request))
        })
        .await?;
        Python::attach(|py| {
            let viewer = uid(request.bind(py))?;
            if let Some(id) = chat_id {
                py.import("code_attention")?.call_method1(
                    "seen",
                    (aid, pid, id, body.getattr(py, "attention")?, viewer),
                )?;
            } else {
                agent_mark_read(
                    &db(py)?,
                    aid,
                    pid.bind(py).extract()?,
                    viewer.extract()?,
                    body.getattr(py, "items")?.bind(py),
                    true,
                )?;
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn workspace_chat_command(
    request: Value,
    aid: i64,
    pid: Value,
    chat_id: Value,
    op: String,
    body: Value,
) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let m = chat(py)?;
                let t = transport(py)?;
                let body = body.bind(py);
                let req = request.bind(py);
                let args = obj!(py,"project"=>&pid);
                let target = (req, aid, &pid, &chat_id);
                if op != "chat_search" {
                    args.set_item("chat", &chat_id)?;
                }
                let args = match op.as_str() {
                    "chat_search" => {
                        t.call_method(
                            "project_request",
                            (req, aid, &pid),
                            Some(&obj!(py,"capability"=>"chat_search")),
                        )?;
                        args.set_item("query", body.getattr("query")?.call_method0("strip")?)?;
                        args
                    }
                    "message_delete" => {
                        m.call_method1("check_pid", (&pid,))?;
                        m.call_method1("check_chat", (&chat_id,))?;
                        m.call_method1("_editable_prompt", target)?;
                        args.set_item("message_id", body.getattr("message_id")?)?;
                        args
                    }
                    "queue_pause" | "queue_edit" => {
                        t.call_method(
                            "project_request",
                            target,
                            Some(&obj!(py,"edit"=>true,"capability"=>"queue_edit")),
                        )?;
                        if op == "queue_pause" {
                            args.set_item("paused", body.getattr("paused")?)?;
                        } else {
                            args.update(body.call_method0("model_dump")?.cast()?)?;
                        }
                        args
                    }
                    "subagents" | "subagent_history" => {
                        t.call_method1("project_request", target)?;
                        m.call_method1("_branch_engine", (req, aid, &chat_id))?;
                        if op == "subagent_history" {
                            args.set_item("request_id", body.getattr("request_id")?)?;
                        }
                        args
                    }
                    "state" => {
                        t.call_method1("project_request", target)?;
                        workspace_state_query(
                            req,
                            (aid, pid.into_bound(py), chat_id.into_bound(py)),
                            body,
                            access(py)?.as_any(),
                            &m.getattr("chat_engine")?,
                            &m.getattr("_agent_settings")?,
                        )?
                    }
                    "stop" => {
                        t.call_method1("project_request", target)?;
                        args
                    }
                    _ => return Err(PyValueError::new_err("unknown chat action")),
                };
                t.call_method("ask", (req, aid, &op), Some(&args))
            })
            .await?;
        Python::attach(|py| match op.as_str() {
            "chat_search" => {
                let items = chat(py)?.call_method(
                    "_search_hits",
                    (&data,),
                    Some(&obj!(py,"single_project"=>true)),
                )?;
                let complete = data
                    .bind(py)
                    .call_method1("get", ("complete",))?
                    .is(pyo3::types::PyBool::new(py, true));
                Ok(obj!(py,"items"=>items,"complete"=>complete)
                    .into_any()
                    .unbind())
            }
            "message_delete" | "stop" => Ok(py.None()),
            _ => chat(py)?.call_method1("_relay", (data,)).map(Bound::unbind),
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        workspace_encode,
        workspace_engine_feature,
        workspace_capability,
        workspace_enabled_engine,
        workspace_project_id,
        workspace_chat_id,
        workspace_own_agent,
        workspace_project_request,
        workspace_check_result,
        workspace_chat_engine,
        workspace_session_open,
        workspace_stream_open,
        workspace_metadata_request,
        workspace_branch_engine,
        workspace_starting_chat,
        workspace_create_chat,
        workspace_seen_request,
        workspace_chat_command
    )
}
