//! Права доступа к проектам, личная память, список участников.
use super::{Dict, db, uid};
use crate::history_listing::{project_history_expire, project_history_revoke};
use crate::project_documents::{
    project_access_list, project_access_read, project_members_guard, project_pin_save,
};
use crate::project_sharing::{dialog_project_members, dialog_project_owner, dialog_project_scope};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;

const GRANTS: &str = " LEFT JOIN chat_project_members g ON g.project_id = p.id AND g.user_id = :uid AND (g.expires IS NULL OR g.expires > :now)";
const VISIBLE: &str =
    "(p.user_id = :uid OR (p.inbox = 0 AND g.role IS NOT NULL AND u.disabled = 0))";
const WRITABLE: &str = "(c.user_id = :uid AND (p.user_id = :uid OR p.role = 'editor'))";
const DIALOGS: &str = "c.deleted IS NULL AND (c.user_id = :uid OR c.protected_used = 0)";

#[pyfunction]
fn chat_project_filters() -> (
    &'static str,
    &'static str,
    String,
    &'static str,
    &'static str,
) {
    let table = format!(" FROM chat_projects p JOIN users u ON u.id = p.user_id{GRANTS}");
    (GRANTS, VISIBLE, table, WRITABLE, DIALOGS)
}

#[pyfunction]
fn chat_project_inbox(uid: &Obj<'_>) -> String {
    format!("inbox-{uid}")
}

#[pyfunction]
fn chat_project_missing(py: Python<'_>) -> PyResult<Obj<'_>> {
    let detail = obj!(py, "code"=>"gone","message"=>"проект не найден");
    py.import("chat_projects")?
        .call_method1("HTTPException", (404, detail))
}

#[pyfunction]
fn chat_project_owned<'py>(uid: &Obj<'py>, pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    dialog_project_owner(&db(uid.py())?, pid, uid)
}

#[pyfunction]
fn chat_project_require<'py>(uid: &Obj<'py>, pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let row = chat_project_owned(uid, pid)?;
    if row.is_none() {
        return Err(PyErr::from_value(chat_project_missing(uid.py())?));
    }
    Ok(row)
}

#[pyfunction]
fn chat_project_expire(py: Python<'_>, now: f64) -> PyResult<()> {
    project_history_expire(&db(py)?, now)
}

#[pyfunction]
#[pyo3(signature=(uid,pid,*,write=false))]
pub(super) fn chat_project_access<'py>(
    uid: &Obj<'py>,
    pid: &Obj<'py>,
    write: bool,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("chat_projects")?;
    let now = app.getattr("clock")?.call_method0("NOW")?;
    let errors = (app.getattr("_gone")?, app.getattr("HTTPException")?);
    project_access_read(
        &db(py)?,
        uid,
        pid,
        &now,
        (app.getattr("PROJECTS")?.extract()?, VISIBLE),
        write,
        errors,
    )
}

#[pyfunction]
fn chat_project_scope<'py>(uid: i64, chat_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    dialog_project_scope(&db(chat_id.py())?, chat_id, uid)
}

#[pyfunction]
fn chat_project_catalog<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    let now = app.getattr("clock")?.call_method0("NOW")?;
    project_access_list(
        &db(py)?,
        &uid(request)?,
        &now,
        (app.getattr("PROJECTS")?.extract()?, VISIBLE),
        &app.getattr("memory")?.getattr("enabled")?,
    )
}

#[pyfunction]
fn chat_project_set_pin<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    pinned: bool,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    let checks = (
        app.getattr("operations")?.getattr("check")?,
        app.getattr("access")?,
        app.getattr("_gone")?,
    );
    project_pin_save(&db(py)?, &uid(request)?, pid, pinned, checks)
}

#[pyfunction]
fn chat_project_memory_scope<'py>(uid: &Obj<'py>, pid: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let project = chat_project_require(uid, pid)?;
    Ok((!project.get_item("inbox")?.is_truthy()?).then(|| pid.clone()))
}

#[pyfunction]
fn chat_project_guard<'py>(request: &Obj<'py>, pid: &Obj<'py>) -> PyResult<()> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    project_members_guard(
        &db(py)?,
        &uid(request)?,
        pid,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("_gone")?,
    )
}

#[pyfunction]
fn chat_project_log(request: &Obj<'_>, kind: &str) -> PyResult<()> {
    let py = request.py();
    let fields = obj!(py,"digest"=>request.getattr("state")?.getattr("digest")?);
    py.import("security_log")?.call_method(
        "record",
        (uid(request)?, format!("project_member_{kind}")),
        Some(&fields),
    )?;
    Ok(())
}

#[pyfunction]
fn chat_project_members<'py>(request: &Obj<'py>, pid: &Obj<'py>) -> PyResult<Dict<'py>> {
    chat_project_guard(request, pid)?;
    dialog_project_members(&db(request.py())?, pid)
}

#[pyfunction]
fn chat_project_revoke_all(uid: Obj<'_>) -> PyResult<i64> {
    project_history_revoke(&db(uid.py())?, uid)
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_project_filters, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_inbox, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_missing, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_owned, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_require, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_expire, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_access, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_scope, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_set_pin, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_memory_scope, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_guard, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_log, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_members, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_revoke_all, m)?)?;
    Ok(())
}
