//! Подготовка копии и предпросмотра, без отправки данных. Получатель проверяется и после ожидания.
use crate::chat_submission::rejected;
use crate::dialog_messages::dialog_message;
use crate::dialog_mutations::cleaner_documents;
use crate::sqlite::Obj;
use crate::turn_start::turn_cleaner_preview;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Preview<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Vec<Obj<'py>>);

fn refuse(app: &Obj<'_>, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        app.getattr("cleaner")?
            .call_method1("refused", (message,))?,
    ))
}

fn recipient<'py>(
    app: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    copy: bool,
) -> PyResult<Pair<'py>> {
    let row = app.call_method1(
        "unprotected",
        (app.call_method1("_chat_row", (uid, chat))?,),
    )?;
    if !copy {
        app.call_method1("_busy", (chat,))?;
    }
    let conn = app.call_method1("_chat_connection", (uid, row.get_item("connection_id")?))?;
    if conn.is_none() || (copy && !conn.getattr("cleaner")?.is_truthy()?) {
        return Err(refuse(app, "Выберите подключение Cleaner")?);
    }
    Ok((conn, row))
}

#[pyfunction]
pub(super) fn chat_cleaner_messages<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    atts: &Bound<'py, PyList>,
    model: &Obj<'py>,
    conn: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = db.py().import("chat")?;
    let edit = app.call_method1("_edit_target", (chat, body))?;
    if app
        .call_method1(
            "_pending_scans",
            (uid, chat, atts, &edit, body.getattr("edit")?),
        )?
        .is_truthy()?
    {
        return Err(rejected(&app, 409, "not_ready", app.getattr("NOT_READY")?)?);
    }
    let handlers = (
        app.getattr("profiles")?.getattr("max_images")?,
        app.getattr("chat_skills")?.getattr("apply")?,
        app.getattr("_edit_files")?,
        app.getattr("chat_core")?,
    );
    let messages = turn_cleaner_preview(
        db,
        uid,
        chat,
        body,
        atts,
        (model.clone(), conn.clone(), edit),
        handlers,
    )?;
    if messages.eq("scan")? {
        return Err(refuse(&app, "Документ ещё не распознан")?);
    }
    if messages.eq("empty")? {
        return Err(refuse(&app, "Нечего переспрашивать")?);
    }
    let row = app.call_method1("_chat_row", (uid, chat))?;
    let role = app.call_method1("_role", (uid, row.get_item("role_id")?))?;
    let system = app.getattr("chat_system")?;
    let base = system.call_method1(
        "base",
        (uid, db.py().None(), role, row.get_item("project_id")?),
    )?;
    system.call_method1("wrap", (base, messages))
}

#[pyfunction]
pub(super) fn chat_cleaner_input<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Preview<'py>> {
    let py = db.py();
    let app = py.import("chat")?;
    let (conn, row) = recipient(&app, uid, chat, false)?;
    let mcp = app.getattr("mcp_client")?;
    if mcp
        .call_method1("present", (uid, row.get_item("mcp_ids")?))?
        .is_truthy()?
        && (!conn.getattr("proxied")?.is_truthy()? || conn.getattr("cleaner")?.is_truthy()?)
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("MCP доступен для моделей через сервер, кроме Cleaner",),
        )?));
    }
    let files = if body.getattr("regenerate")?.is_truthy()? {
        PyList::empty(py)
    } else {
        app.call_method(
            "_free_attachments",
            (uid, body.getattr("attachment_ids")?),
            Some(&obj!(py, "through_cleaner"=>true)),
        )?
        .cast_into()?
    };
    let saved = if app.call_method1("_edit_target", (chat, body))?.is_none() {
        PyList::empty(py).into_any()
    } else {
        app.call_method1(
            "_edit_files",
            (
                body.getattr("edit")?,
                app.call_method1("_attachments", (chat,))?,
            ),
        )?
    };
    app.call_method1("_validate_turn", (body, &files, saved))?;
    let model = row.get_item("model")?;
    if !model.is_truthy()? {
        return Err(refuse(&app, "Выберите модель диалога")?);
    }
    let messages = chat_cleaner_messages(db, uid, chat, body, &files, &model, &conn)?;
    let rules = body
        .getattr("cleaner_rules")?
        .try_iter()?
        .map(|rule| rule?.call_method0("model_dump"))
        .collect::<PyResult<_>>()?;
    Ok((conn, model, messages, rules))
}

#[pyfunction]
pub(super) fn chat_cleaner_copy<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let py = db.py();
    let app = py.import("chat")?;
    let (conn, _) = recipient(&app, uid, chat, true)?;
    let message = dialog_message(db, id, chat)?;
    if message.is_none() {
        return Err(PyErr::from_value(app.call_method0("_gone")?));
    }
    let files = app
        .call_method1("_attachments", (chat,))?
        .call_method1("get", (id, PyList::empty(py)))?;
    let Some(documents) = cleaner_documents(files.cast()?)? else {
        return Err(refuse(&app, "Документ ещё не распознан")?);
    };
    let text = app.call_method1("_content", (message.get_item("content")?, documents))?;
    Ok((conn, text))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_cleaner_messages, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cleaner_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cleaner_copy, m)?)?;
    Ok(())
}
