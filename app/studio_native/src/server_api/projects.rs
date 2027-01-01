//! Права участников, срок приглашения и момент отзыва доступа.
use super::{db, http, now, reject, uid};
use crate::{
    async_task::{Task, Value},
    project_membership::{
        member_listing, member_notify_revoked, member_project_role, member_projects, owner_grants,
    },
    project_records::project_drop_grants,
    sqlite::Obj,
    workspace_members::workspace_member_event,
    workspace_permissions::{
        workspace_accessible_agent, workspace_depart, workspace_expire_members,
        workspace_grants_removed, workspace_invite, workspace_withdraw,
    },
};
use pyo3::prelude::*;
use pyo3::types::PyList;

fn access(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("project_access")
}

#[pyfunction]
fn project_expire_members(py: Python<'_>) -> PyResult<()> {
    let m = access(py)?;
    workspace_expire_members(
        &db(py)?,
        &py.import("clock")?.getattr("NOW")?,
        &m.getattr("wake")?,
        &m.getattr("log")?,
    )
}

#[pyfunction]
fn project_memberships<'py>(uid: &Obj<'py>, aid: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = uid.py();
    project_expire_members(py)?;
    member_projects(
        &db(py)?,
        uid,
        aid,
        access(py)?.getattr("LIVE")?.extract()?,
        &now(py)?,
    )
}

#[pyfunction]
fn project_current_role<'py>(
    uid: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = uid.py();
    member_project_role(
        &db(py)?,
        uid,
        aid,
        pid,
        access(py)?.getattr("LIVE")?.extract()?,
        &py.import("clock")?.getattr("NOW")?,
    )
}

#[pyfunction]
fn project_editable(request: &Obj<'_>, aid: &Obj<'_>, pid: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let m = access(py)?;
    if m.call_method1("role", (uid(request)?, aid, pid))?
        .eq("viewer")?
    {
        return reject(py, 403, "readonly", m.getattr("READONLY")?.extract()?);
    }
    Ok(())
}

#[pyfunction(signature=(uid,aid,pid=None,*,shared=false))]
fn project_accessible(
    py: Python<'_>,
    uid: i64,
    aid: i64,
    pid: Option<Value>,
    shared: bool,
) -> PyResult<Obj<'_>> {
    workspace_accessible_agent(
        &db(py)?,
        uid,
        aid,
        pid.unwrap_or_else(|| py.None()).bind(py),
        shared,
        &access(py)?.getattr("projects")?,
        &http(py)?,
    )
}

#[pyfunction]
fn project_owner<'py>(request: &Obj<'py>, aid: i64) -> PyResult<Obj<'py>> {
    project_accessible(request.py(), uid(request)?.extract()?, aid, None, false)
}

#[pyfunction]
fn project_wake_revoked(grants: &Obj<'_>) -> PyResult<()> {
    let py = grants.py();
    let code = py.import("claude_code")?;
    member_notify_revoked(
        grants,
        code.getattr("PDFS")?.cast()?,
        code.getattr("code_visualizations")?
            .getattr("VIEWS")?
            .cast()?,
        py.import("bridge")?.getattr("WATCHERS")?.cast()?,
    )
}

#[pyfunction]
fn project_granted(py: Python<'_>, owner_id: i64) -> PyResult<Bound<'_, PyList>> {
    project_expire_members(py)?;
    owner_grants(&db(py)?, owner_id)
}

#[pyfunction]
fn project_revoke(request: &Obj<'_>, aid: i64, pid: &str, uid: i64) -> PyResult<bool> {
    let py = request.py();
    let m = access(py)?;
    workspace_withdraw(
        &db(py)?,
        request,
        (aid, pid, uid),
        (
            m.getattr("owner")?,
            m.getattr("wake")?,
            m.getattr("_journal")?,
            m.getattr("log")?,
        ),
    )
}

#[pyfunction]
fn project_remove_member(request: &Obj<'_>, aid: i64, pid: &str, uid: i64) -> PyResult<()> {
    let py = request.py();
    access(py)?.call_method1("owner", (request, aid))?;
    py.import("claude_code")?
        .call_method1("check_pid", (pid,))?;
    project_revoke(request, aid, pid, uid)?;
    Ok(())
}

#[pyfunction]
fn project_member_request(request: Value, aid: i64, pid: Value, body: Option<Value>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| access(py)?.call_method1("_check", (&request, aid, &pid)))
            .await?;
        Python::attach(|py| {
            let m = access(py)?;
            let result = if let Some(body) = body {
                workspace_invite(
                    &db(py)?,
                    request.bind(py),
                    (aid, pid.into_bound(py)),
                    body.bind(py),
                    (
                        m.getattr("TERMS")?.cast_into()?,
                        py.import("bridge")?.getattr("LINKS")?.cast_into()?,
                    ),
                    (
                        py.import("email_accounts")?.getattr("limit_recipients")?,
                        py.import("clock")?.getattr("NOW")?,
                        m.getattr("expire")?,
                        http(py)?,
                    ),
                    (
                        m.getattr("owner")?,
                        m.getattr("_journal")?,
                        m.getattr("log")?,
                    ),
                )?
            } else {
                project_expire_members(py)?;
                member_listing(
                    &db(py)?,
                    aid,
                    pid.bind(py),
                    m.getattr("LIVE")?.extract()?,
                    &now(py)?,
                )?
            };
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn project_member_event(request: &Obj<'_>, row: &Obj<'_>, kind: &str) -> PyResult<()> {
    let py = request.py();
    workspace_member_event(
        request,
        row,
        kind,
        (
            py.import("auth")?.getattr("client_ip")?,
            py.import("security_log")?.getattr("record")?,
            py.import("bridge")?.into_any(),
        ),
    )
}

#[pyfunction]
fn project_remove_grants(grants: &Obj<'_>) -> PyResult<()> {
    project_drop_grants(&db(grants.py())?, grants)
}

#[pyfunction]
fn project_notify_members(request: &Obj<'_>, grants: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let m = access(py)?;
    workspace_grants_removed(
        &db(py)?,
        request,
        grants,
        (
            m.getattr("wake")?,
            m.getattr("_journal")?,
            m.getattr("log")?,
        ),
    )
}

#[pyfunction]
fn project_leave(request: &Obj<'_>, aid: i64) -> PyResult<usize> {
    let py = request.py();
    let m = access(py)?;
    workspace_depart(
        &db(py)?,
        request,
        aid,
        (
            m.getattr("wake")?,
            py.import("auth")?.getattr("client_ip")?,
            py.import("security_log")?.getattr("record")?,
            py.import("bridge")?.into_any(),
        ),
        &py.import("claude_code")?.getattr("MEMBER")?,
        &http(py)?,
        &m.getattr("log")?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        project_expire_members,
        project_memberships,
        project_current_role,
        project_editable,
        project_accessible,
        project_owner,
        project_wake_revoked,
        project_granted,
        project_revoke,
        project_remove_member,
        project_member_request,
        project_member_event,
        project_remove_grants,
        project_notify_members,
        project_leave
    )
}
