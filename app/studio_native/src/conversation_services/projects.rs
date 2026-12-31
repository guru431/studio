//! Права на проекты чата и допуск к личной памяти. Предпросмотр выдачи
//! проверяет получателя и не предоставляет доступа к чужой переписке.
use super::{db, new_id, uid};
use crate::chat_submission::rejected;
use crate::history_listing::{project_history_preview, project_history_read};
use crate::project_documents::{project_grant_member, project_save_card};
use crate::project_sharing::{
    dialog_project_recipient, dialog_project_revoke, dialog_project_role,
};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;

fn member_owner<'py>(request: &Obj<'py>, pid: &Obj<'py>, write: bool) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    app.call_method1("_member_owner", (request, pid))?;
    let user = uid(request)?;
    if write {
        app.getattr("operations")?.call_method1("check", (&user,))?;
    }
    Ok(user)
}

#[pyfunction]
fn chat_project_save<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    let user = uid(request)?;
    app.getattr("operations")?.call_method1("check", (&user,))?;
    let create = pid.is_none();
    let id = if create { new_id(py)? } else { pid.clone() };
    let checks = (
        app.getattr("memory")?.getattr("enabled")?,
        app.getattr("_gone")?,
        app.getattr("HTTPException")?,
    );
    project_save_card(
        &db(py)?,
        user.extract()?,
        &id,
        body,
        create,
        &py.import("clock")?.getattr("NOW")?,
        checks,
    )
}

#[pyfunction]
fn chat_project_recipient<'py>(user: &Obj<'py>, login: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = user.py();
    match dialog_project_recipient(&db(py)?, user.extract()?, login)? {
        Some(id) => Ok(id),
        None => Err(rejected(
            py.import("chat_projects")?.as_any(),
            404,
            "gone",
            "пользователь не найден",
        )?),
    }
}

#[pyfunction]
fn chat_project_invite<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    preview: bool,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    let user = member_owner(request, pid, !preview)?;
    py.import("email_accounts")?
        .call_method1("limit_recipients", (request,))?;
    if preview {
        let member = chat_project_recipient(&user, &body.getattr("login")?)?;
        let writable = app.getattr("DIALOG_WRITABLE")?;
        let limits = (app.getattr("PREVIEW_PAGE")?.extract()?, writable.extract()?);
        return project_history_preview(
            &db(py)?,
            user.extract()?,
            pid,
            &member,
            body,
            limits,
            &py.import("chat_project_files")?.getattr("member_preview")?,
        );
    }
    let member = project_grant_member(
        &db(py)?,
        &user,
        pid,
        body,
        &app.getattr("TERMS")?,
        &app.getattr("_recipient")?,
        &py.import("clock")?.getattr("NOW")?,
    )?;
    let Some(id) = member else {
        return Err(rejected(
            &app,
            409,
            "conflict",
            "пользователю уже открыт доступ",
        )?);
    };
    app.call_method1("_access_log", (request, "add"))?;
    Ok(obj!(py,"id"=>id))
}

#[pyfunction]
fn chat_project_member<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    member: &Obj<'py>,
    role: &Obj<'py>,
) -> PyResult<()> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    member_owner(request, pid, true)?;
    if role.is_none() {
        if dialog_project_revoke(&db(py)?, pid, member)? != 0 {
            app.call_method1("_access_log", (request, "remove"))?;
        }
    } else {
        if dialog_project_role(&db(py)?, role, pid, member)? == 0 {
            return Err(PyErr::from_value(app.call_method0("_gone")?));
        }
        app.call_method1("_access_log", (request, "change"))?;
    }
    Ok(())
}

#[pyfunction]
fn chat_project_leave<'py>(request: &Obj<'py>, pid: &Obj<'py>) -> PyResult<()> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    let user = uid(request)?;
    app.getattr("operations")?.call_method1("check", (&user,))?;
    if app
        .call_method1("access", (&user, pid))?
        .get_item("role")?
        .is_none()
    {
        return Err(PyErr::from_value(app.call_method0("_gone")?));
    }
    dialog_project_revoke(&db(py)?, pid, &user)?;
    let opts = obj!(py,"digest"=>request.getattr("state")?.getattr("digest")?,"detail"=>"chat");
    app.getattr("security_log")?
        .call_method("record", (user, "project_leave"), Some(&opts))?;
    Ok(())
}

#[pyfunction]
fn chat_project_dialog<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("chat_projects")?;
    let user = uid(request)?;
    app.call_method1("access", (&user, pid))?;
    match project_history_read(&db(py)?, user.extract()?, pid, chat)? {
        Some(dialog) => Ok(dialog),
        None => Err(rejected(&app, 404, "gone", "такого диалога нет")?),
    }
}

#[pyfunction]
fn chat_project_memory<'py>(
    request: &Obj<'py>,
    pid: &Obj<'py>,
    text: &Obj<'py>,
    item: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let user = uid(request)?;
    let app = py.import("chat_projects")?;
    if !text.is_none() {
        app.getattr("operations")?.call_method1("check", (&user,))?;
    }
    let scope = app.call_method1("_memory_scope", (&user, pid))?;
    let memory = app.getattr("memory")?;
    if !text.is_none() {
        return Ok(obj!(py,"id"=>memory.call_method1("save",(user,text,scope))?).into_any());
    }
    if item.is_none() {
        return Ok(obj!(py,"items"=>memory.call_method1("list_for",(user,scope))?).into_any());
    }
    if !memory
        .call_method1("forget", (user, item, scope))?
        .is_truthy()?
    {
        return Err(rejected(&app, 404, "gone", "запись памяти не найдена")?);
    }
    Ok(py.None().into_bound(py))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_project_save, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_recipient, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_invite, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_member, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_leave, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_memory, m)?)?;
    Ok(())
}
