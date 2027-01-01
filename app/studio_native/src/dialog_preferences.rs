//! Настройки моделей и получателей, контекст проекта и правки библиотек владельца.
use crate::dialog_delivery::{dialog_controls, dialog_web_controls};
use crate::dialog_output::system_text;
use crate::dialog_rules::dialog_tool_support;
use crate::dialog_state::dialog_timezone;
use crate::dialog_turns::{dialog_model_changed, dialog_profile_fields, dialog_source_flags};
use crate::library_templates::{
    library_account_role, library_account_skill, library_edit_role, library_edit_skill,
};
use crate::reasoning::dialog_settings;
use crate::sqlite::Obj;
use crate::streaming::model_vision;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Providers<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type Checks<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);

#[pyfunction]
pub(super) fn dialog_model_controls<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    card: &Dict<'py>,
    selection: (Obj<'py>, Obj<'py>),
    providers: Providers<'py>,
    checks: Checks<'py>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let (item, model_tool) = selection;
    let (sections, api, mcp, tools, sources, profiles, web) = providers;
    let (free, mcp_endpoint, transcript, thinking_mode, consent_state, role, needs_web, denied) =
        checks;
    let mut model = row.get_item("model")?;
    if !model.is_truthy()? {
        model = PyString::new(py, "").into_any();
    }
    let present = !conn.is_none();
    let out = dialog_source_flags(
        card,
        row,
        conn,
        present
            && sections
                .call_method1("is_local", (conn, &model))?
                .is_truthy()?,
        present && api.call_method1("dropped", (conn,))?.is_truthy()?,
        present && free.call1((conn, &model))?.is_truthy()?,
    )?;
    let mut endpoint = if present {
        api.call_method1("chat_recipient", (conn, &model))?
    } else {
        py.None().into_bound(py)
    };
    let sid = row.get_item("mcp_model_sid")?;
    if !sid.is_none() {
        out.set_item(
            "mcp_attachments",
            tools.call_method1("chat_attachments", (&model_tool,))?,
        )?;
        let source = mcp
            .call_method1("row", (uid, sid))
            .and_then(|item| mcp_endpoint.call1((item,)));
        endpoint = match source {
            Ok(value) => value,
            Err(e) if e.matches(py, &denied)? => py.None().into_bound(py),
            Err(e) => return Err(e),
        };
    }
    let external = !endpoint.is_none()
        && !out
            .as_any()
            .get_item("transcript_consent_free")?
            .is_truthy()?
        && transcript
            .call1((row.get_item("id")?, endpoint, &model))?
            .get_item(0)?
            .is_truthy()?;
    out.set_item("external", external)?;
    let controls = tools.call_method1("chat_controls", (model_tool,))?;
    dialog_web_controls(&out, &controls, &item, conn, &web)?;
    let thinking = if present {
        thinking_mode.call1((conn, model))?
    } else {
        controls.get_item("thinking_ok")?
    };
    let levels = if present && profiles.call_method1("effort_ok", (conn,))?.is_truthy()? {
        py.import("builtins")?
            .call_method1("list", (profiles.getattr("EFFORTS")?,))?
    } else {
        controls.get_item("effort_levels")?
    };
    let ids = sources.call_method1("dialog_servers", (uid, row, conn))?;
    let settings = dialog_settings(
        row,
        &thinking,
        &levels,
        &ids,
        sources.getattr("ON")?.extract()?,
    )?;
    dialog_controls(
        &out,
        row,
        &controls,
        &settings,
        &consent_state.call1((uid, row))?,
        &role.call1((uid, row.get_item("role_id")?))?,
        &needs_web,
    )
}

#[pyfunction]
pub(super) fn dialog_model_admit<'py>(
    uid: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    ids: &Obj<'py>,
    handlers: Four<'py>,
) -> PyResult<bool> {
    let (dropped, mcp, forced, pair) = handlers;
    if dropped.call1((conn,))?.is_truthy()? {
        return Ok(false);
    }
    if !ids.is_none()
        && (!conn.getattr("proxied")?.is_truthy()? || conn.getattr("cleaner")?.is_truthy()?)
        && mcp.call_method1("present", (uid, ids))?.is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("MCP доступен для моделей через сервер, кроме Cleaner",),
        )?));
    }
    forced.call1((conn, "chat", model))?;
    if conn.getattr("shared")?.is_truthy()? {
        pair.call1((uid, conn.getattr("id")?, model))?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn dialog_model_vision(
    conn: &Obj<'_>,
    model: &Obj<'_>,
    settings: &Obj<'_>,
    passport: &Obj<'_>,
) -> PyResult<bool> {
    if conn.is_none()
        || conn.getattr("cleaner")?.is_truthy()?
        || conn.getattr("routed")?.is_truthy()?
    {
        return Ok(false);
    }
    let configured = settings
        .call1((conn, "chat", model))?
        .call_method1("get", ("capabilities",))?;
    if !configured.is_none() {
        return configured.contains("vision");
    }
    Ok(model_vision(&passport.call1((conn,))?, model.extract()?))
}

#[pyfunction]
pub(super) fn dialog_context_text<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    context: (Obj<'py>, Obj<'py>, Obj<'py>),
    labels: Four<'py>,
    limits: (usize, usize, usize, usize),
    handlers: Five<'py>,
) -> PyResult<String> {
    let py = db.py();
    let (conn, role, project_id) = context;
    let (today, now, profile_text, owned, memory) = handlers;
    let zone = dialog_timezone(db, uid)?.get_item(0)?;
    let date = today.call1((now.call0()?, zone))?;
    let profile = if conn.is_none() {
        "".into_bound_py_any(py)?
    } else {
        profile_text.call1((conn,))?
    };
    let none = py.None().into_bound(py);
    let project = if project_id.is_truthy()? {
        owned.call1((uid, &project_id))?
    } else {
        none.clone()
    };
    let scope = if project_id.is_truthy()?
        && !(project.is_truthy()? && project.get_item("inbox")?.is_truthy()?)
    {
        &project_id
    } else {
        &none
    };
    let remembered = memory.call1((uid, scope))?;
    let context = if project.is_truthy()? {
        project.get_item("context")?
    } else {
        none
    };
    let labels = (
        labels.0.extract()?,
        labels.1.extract()?,
        labels.2.extract()?,
        labels.3.extract()?,
    );
    system_text(
        date.extract()?,
        profile.extract()?,
        &role,
        &context,
        remembered.extract()?,
        labels,
        limits,
    )
}

#[pyfunction]
pub(super) fn dialog_select_model<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    current: &Obj<'py>,
    body: &Obj<'py>,
    changes: &Dict<'py>,
    target: &Obj<'py>,
    handlers: Five<'py>,
) -> PyResult<()> {
    let (pair, policy, mcp, busy, words) = handlers;
    let py = uid.py();
    let sid = body.getattr("mcp_model_sid")?;
    if !sid.is_none() {
        if dialog_model_changed(current, row, true)? {
            return Err(PyErr::from_value(mcp.call_method1(
                "refused",
                ("Диалог изменился — выберите модель заново", "changed"),
            )?));
        }
        if current.get_item("protected_used")?.is_truthy()?
            && !policy
                .call_method1(
                    "mcp_model_trusted",
                    (mcp.call_method1("row", (uid, &sid))?,),
                )?
                .is_truthy()?
        {
            return Err(PyErr::from_value(
                mcp.call_method1("refused", (words, "protected"))?,
            ));
        }
        busy.call1((row.get_item("id")?,))?;
        changes.set_item("connection_id", py.None())?;
        changes.set_item("model", body.getattr("model")?)?;
        changes.set_item("mcp_model_sid", sid)?;
    } else {
        let mut id = target.get_item(0)?;
        let mut model = target.get_item(1)?;
        if id.is_none() {
            id = row.get_item("connection_id")?;
        }
        if !model.is_truthy()? {
            model = row.get_item("model")?;
        }
        let (conn, model): (Obj<'py>, Obj<'py>) = pair.call1((uid, id, model))?.extract()?;
        if row.get_item("protected_used")?.is_truthy()?
            && !policy
                .call_method1("api_model_trusted", (&conn,))?
                .is_truthy()?
        {
            return Err(PyErr::from_value(
                mcp.call_method1("refused", (words, "protected"))?,
            ));
        }
        changes.set_item("connection_id", conn.getattr("id")?)?;
        changes.set_item("model", model)?;
        changes.set_item("mcp_model_sid", py.None())?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_adjust_profile<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    changes: &Dict<'py>,
    checks: Four<'py>,
) -> PyResult<Option<&'static str>> {
    let (get_role, get_chat, present, connection) = checks;
    if body.getattr("model_fields_set")?.contains("role_id")? {
        let role = body.getattr("role_id")?;
        if !role.is_none() && get_role.call1((uid, role))?.is_none() {
            return Ok(Some("role"));
        }
    }
    changes.update(dialog_profile_fields(body)?.as_mapping())?;
    if changes.contains("mcp_ids")? || changes.contains("connection_id")? {
        let row = get_chat.call1((uid, chat))?;
        let mut ids = body.getattr("mcp_ids")?;
        if ids.is_none() {
            ids = present.call1((uid, row.get_item("mcp_ids")?))?;
        }
        let cid = changes.call_method1("get", ("connection_id", row.get_item("connection_id")?))?;
        let conn = connection.call1((uid, cid))?;
        if !dialog_tool_support(&ids, changes, &row, &conn)? {
            return Ok(Some("tools"));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn dialog_update_role<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ident: &Obj<'py>,
    name: Obj<'py>,
    text: Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some(row) = library_account_role(db, uid, ident)? else {
        return Ok(None);
    };
    library_edit_role(db, &row, name, text, &now.call0()?, ident, false)?;
    library_account_role(db, uid, ident)
}

#[pyfunction]
pub(super) fn dialog_update_skill<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ident: &Obj<'py>,
    body: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if library_account_skill(db, uid, ident)?.is_none() {
        return Ok(None);
    }
    library_edit_skill(db, body, ident, uid, &now.call0()?)?;
    library_account_skill(db, uid, ident)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_model_controls, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_model_admit, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_model_vision, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_context_text, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_select_model, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_adjust_profile, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_update_role, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_update_skill, m)?)?;

    Ok(())
}
