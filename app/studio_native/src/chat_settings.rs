//! Изменение диалога. Право вернуть свой диалог из проекта уже права
//! редактирования. Остальные настройки проверяются по будущему получателю.
use crate::chat_submission::rejected;
use crate::dialog_preferences::{dialog_adjust_profile, dialog_select_model};
use crate::dialog_queries_live::dialog_apply_patch;
use crate::dialog_rules::{dialog_profile_issue, dialog_profile_target};
use crate::dialog_state::{dialog_create, dialog_return_to_inbox};
use crate::dialog_turns::dialog_patch_fields;
use crate::preferences::mcp_patch;
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Change<'py> = (bool, Option<Obj<'py>>, Option<Dict<'py>>);
type Setting<'py> = (Obj<'py>, Dict<'py>, Obj<'py>, Option<Obj<'py>>);
const PAUSE: &str = "сначала ответьте на вопрос или снимите паузу диалога";

fn project<'py>(
    app: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    create: bool,
) -> PyResult<Obj<'py>> {
    let projects = app.getattr("chat_projects")?;
    let mut id = body.getattr("project_id")?;
    if !id.is_truthy()? {
        id = projects.call_method1("inbox", (uid,))?;
        if create {
            return Ok(id);
        }
    }
    projects
        .call_method("access", (uid, id), Some(&obj!(uid.py(),"write"=>true)))?
        .get_item("id")
}

#[pyfunction]
pub(super) fn chat_create_record<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    uuid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let app = py.import("chat_dialogs")?;
    let model = body.getattr("model")?;
    let pair = if body.getattr("mcp_model_sid")?.is_none() {
        let (conn, model): Pair<'py> = app
            .call_method1("_chat_pair", (uid, body.getattr("connection_id")?, model))?
            .extract()?;
        (conn.getattr("id")?, model)
    } else {
        app.getattr("operations")?.call_method1("check", (uid,))?;
        (py.None().into_bound(py), model)
    };
    let pid = project(&app, uid, body, true)?;
    let chat = uuid.call0()?.getattr("hex")?;
    dialog_create(db, uid.extract()?, &chat, &pid, pair, body, &now.call0()?)?;
    Ok(chat)
}

#[pyfunction]
pub(super) fn chat_change_input<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Change<'py>> {
    let py = uid.py();
    let app = py.import("chat_dialogs")?;
    let load = app.getattr("_chat_row")?;
    let fields = body.getattr("model_fields_set")?;
    if fields.len()? == 1 && fields.contains("project_id")? {
        let id = body.getattr("project_id")?;
        let inbox = app
            .getattr("chat_projects")?
            .call_method1("inbox", (uid,))?;
        if id.is_none() || id.eq(&inbox)? {
            let current = load.call((uid, chat), Some(&obj!(py,"write"=>false)))?;
            if !current.get_item("project_id")?.eq(&inbox)? {
                app.call_method1("_busy", (chat,))?;
                app.getattr("operations")?.call_method1("check", (uid,))?;
                return Ok((true, Some(inbox), None));
            }
            return Ok((true, None, None));
        }
    }
    load.call1((uid, chat))?;
    let changes = dialog_patch_fields(body)?;
    let row = if !body.getattr("mcp_model_sid")?.is_none() {
        let row = load.call1((uid, chat))?;
        let conn = app.call_method1("_chat_connection", (uid, row.get_item("connection_id")?))?;
        if !conn.is_none()
            && (conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()?)
        {
            return Err(PyErr::from_value(app.getattr("mcp_client")?.call_method1(
                "refused",
                (
                    "Диалог с Cleaner нельзя переключить на MCP",
                    "cleaner_forced",
                ),
            )?));
        }
        Some(row)
    } else {
        None
    };
    Ok((false, row, Some(changes)))
}

#[pyfunction]
pub(super) fn chat_return_inbox<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    inbox: &Obj<'py>,
    cancel: bool,
    pending: &Obj<'py>,
) -> PyResult<()> {
    if pending.call_method1("open_views", (chat,))?.is_truthy()? {
        if !cancel {
            let fields = obj!(db.py(),"code"=>"busy","can_cancel_pending"=>true,"message"=>PAUSE);
            return Err(PyErr::from_value(
                pending.call_method1("HTTPException", (409, fields))?,
            ));
        }
        pending.call_method1("supersede", (chat,))?;
    }
    dialog_return_to_inbox(db, inbox, chat, uid)
}

#[pyfunction]
pub(super) fn chat_change_target<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    before: &Obj<'py>,
    changes: &Dict<'py>,
) -> PyResult<Setting<'py>> {
    let py = uid.py();
    let app = py.import("chat_dialogs")?;
    let load = app.getattr("_chat_row")?;
    let checks = (
        app.getattr("_chat_pair")?,
        app.getattr("protected_policy")?,
        app.getattr("mcp_client")?,
        app.getattr("_busy")?,
        app.getattr("PROTECTED_OUT")?,
    );
    let none = py.None().into_bound(py);
    if !before.is_none() {
        app.getattr("operations")?.call_method1("check", (uid,))?;
        dialog_select_model(
            uid,
            before,
            &load.call1((uid, chat))?,
            body,
            changes,
            &none,
            checks,
        )?;
    } else if let Some(target) = dialog_profile_target(body)? {
        dialog_select_model(
            uid,
            &load.call1((uid, chat))?,
            &none,
            body,
            changes,
            target.into_pyobject(py)?.as_any(),
            checks,
        )?;
    }
    let row = load.call1((uid, chat))?;
    let destination = py
        .get_type::<PyDict>()
        .call1((&row,))?
        .cast_into::<PyDict>()?;
    destination.update(changes.as_mapping())?;
    let conn = app.call_method1(
        "_chat_connection",
        (uid, destination.as_any().get_item("connection_id")?),
    )?;
    let sid = destination.as_any().get_item("mcp_model_sid")?;
    let probe = !sid.is_none()
        && (body.getattr("web")?.is_truthy()?
            || !body.getattr("effort")?.is_none()
            || !body.getattr("thinking")?.is_none());
    Ok((row, destination, conn, probe.then_some(sid)))
}

fn change_tools<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    changes: &Dict<'py>,
    client: &Obj<'py>,
    on: &Obj<'py>,
) -> PyResult<()> {
    let py = uid.py();
    let ids = body.getattr("mcp_ids")?;
    if !ids.is_none() {
        client.call_method1("selected", (uid, &ids))?;
    }
    let result = mcp_patch(
        row,
        &ids,
        &body.getattr("mcp_off")?,
        &body.getattr("mcp_tools_off")?,
        &body.getattr("mcp_tools_on")?,
        on.extract()?,
        client.getattr("MAX_TOOLS")?.extract()?,
    );
    match result {
        Ok(fields) => changes.update(fields.as_mapping()),
        Err(error) if error.is_instance_of::<PyValueError>(py) => {
            let reason = error.value(py).str()?;
            let words = if reason.as_any().eq("off")? {
                "Неверный список выключенных MCP"
            } else if reason.as_any().eq("tools")? {
                "Неверный список инструментов MCP"
            } else {
                return Err(error);
            };
            Err(PyErr::from_value(
                client.call_method1("refused", (words, "invalid", 422))?,
            ))
        }
        Err(error) => Err(error),
    }
}

#[pyfunction]
pub(super) fn chat_apply_changes<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    changes: &Dict<'py>,
    target: Setting<'py>,
    choice: Pair<'py>,
    pending: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("chat_dialogs")?;
    let (row, destination, conn, probe) = target;
    let (item, model_tool) = choice;
    let chat = row.get_item("id")?;
    let load = app.getattr("_chat_row")?;
    let client = app.getattr("mcp_client")?;
    if probe.is_some() {
        let dict = py.get_type::<PyDict>();
        if !dict
            .call1((load.call1((uid, &chat))?,))?
            .eq(dict.call1((&row,))?)?
        {
            return Err(PyErr::from_value(client.call_method1(
                "refused",
                ("Диалог изменился — повторите настройку", "changed"),
            )?));
        }
    }
    let controls = app
        .getattr("mcp_sections")?
        .call_method1("chat_controls", (model_tool,))?;
    change_tools(
        uid,
        &row,
        body,
        changes,
        &client,
        &app.getattr("mcp_sources")?.getattr("ON")?,
    )?;
    let route = app.getattr("cleaner_route")?;
    let checks = (
        route.getattr("web_allowed")?,
        app.getattr("_thinking_mode")?,
        app.getattr("profiles")?.getattr("effort_ok")?,
    );
    match dialog_profile_issue(body, &row, &destination, &conn, &item, &controls, checks)? {
        Some("cleaner") => {
            return Err(PyErr::from_value(app.getattr("cleaner")?.call_method1(
                "refused",
                ("Интернет недоступен в подключении Cleaner: поисковые запросы уходят отдельно",),
            )?));
        }
        Some("protected") => {
            return Err(rejected(
                &app,
                409,
                "protected",
                app.getattr("PROTECTED_WEB")?,
            )?);
        }
        Some("cleaner_web") => {
            return Err(rejected(
                &app,
                409,
                "cleaner_web",
                route.getattr("WEB_ONLY")?,
            )?);
        }
        Some("tools") => {
            return Err(PyErr::from_value(client.call_method1(
                "refused",
                ("Модель MCP не объявляет поддержку инструментов",),
            )?));
        }
        Some("thinking") => {
            return Err(rejected(
                &app,
                409,
                "no_thinking",
                app.getattr("NO_THINKING")?,
            )?);
        }
        Some("effort") => return Err(rejected(&app, 409, "no_effort", app.getattr("NO_EFFORT")?)?),
        _ => {}
    }
    let roles = app.getattr("roles")?;
    let checks = (
        roles.getattr("get")?,
        load.clone(),
        client.getattr("present")?,
        app.getattr("_chat_connection")?,
    );
    match dialog_adjust_profile(uid, &chat, body, changes, checks)? {
        Some("role") => {
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (404, roles.getattr("GONE")?))?,
            ));
        }
        Some("tools") => {
            return Err(PyErr::from_value(client.call_method1(
                "refused",
                ("MCP доступен для моделей через сервер, кроме Cleaner",),
            )?));
        }
        _ => {}
    }
    if body.getattr("model_fields_set")?.contains("project_id")? {
        app.getattr("operations")?.call_method1("check", (uid,))?;
        let pid = project(&app, uid, body, false)?;
        if !pid.eq(load.call1((uid, &chat))?.get_item("project_id")?)? {
            app.call_method1("_busy", (&chat,))?;
            if pending.call_method1("open_views", (&chat,))?.is_truthy()? {
                return Err(rejected(&app, 409, "busy", PAUSE)?);
            }
            changes.set_item("project_id", pid)?;
        }
    }
    dialog_apply_patch(db, uid, &chat, changes, &load)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_create_record, m)?)?;
    m.add_function(wrap_pyfunction!(chat_change_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_return_inbox, m)?)?;
    m.add_function(wrap_pyfunction!(chat_change_target, m)?)?;
    m.add_function(wrap_pyfunction!(chat_apply_changes, m)?)?;
    Ok(())
}
