//! Повторная проверка хода, согласия на расшифровку и возобновление после карточки.
use crate::dialog_messages::{dialog_expire_browser, dialog_pending_card};
use crate::dialog_state::dialog_current;
use crate::dialog_turns::{dialog_model_changed, pending_answer};
use crate::share_activity::pending_status;
use crate::sqlite::Obj;
use crate::turn_start::turn_source_tools;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn turn_current_dialog<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    write: bool,
    projects: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    projects.call_method1("expire", (now.call0()?,))?;
    let row = dialog_current(db, chat, uid)?;
    if !row.is_none() {
        let project = row.get_item("project_id")?;
        if project.is_truthy()? {
            projects.call_method(
                "access",
                (uid, project),
                Some(&obj!(db.py(),"write"=>write)),
            )?;
        }
    }
    Ok(row)
}

fn uploads<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    body: &Obj<'py>,
    free: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let through = conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()?;
    let kwargs =
        obj!(uid.py(),"protected"=>row.get_item("protected_used")?,"through_cleaner"=>through);
    free.call((uid, body.getattr("attachment_ids")?), Some(&kwargs))
}

#[pyfunction]
pub(super) fn turn_dialog_uploads<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    body: &Obj<'py>,
    handlers: Five<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = uid.py();
    let (target, free, kept, attachments, validate) = handlers;
    let chat = row.get_item("id")?;
    let edit = target.call1((&chat, body))?;
    let files = if body.getattr("regenerate")?.is_truthy()? {
        PyList::empty(py).into_any()
    } else {
        uploads(uid, row, conn, body, &free)?
    };
    let saved = if edit.is_none() {
        PyList::empty(py).into_any()
    } else {
        kept.call1((body.getattr("edit")?, attachments.call1((chat,))?))?
    };
    validate.call(
        (body, &files, saved),
        Some(&obj!(py,"routed"=>conn.getattr("routed")?)),
    )?;
    Ok((edit, files))
}

#[pyfunction]
pub(super) fn turn_current_route<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    files: &Obj<'py>,
    target: Triple<'py>,
    handlers: Five<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = uid.py();
    let (conn, mut model, mut limit) = target;
    let (get, pair, messages, cleaner, options) = handlers;
    let unchanged = || -> PyResult<bool> {
        let row = get.call1((uid, chat))?;
        Ok(row.get_item("connection_id")?.eq(conn.getattr("id")?)?
            && row.get_item("model")?.eq(&model)?)
    };
    if conn.getattr("shared")?.is_truthy()? {
        if !unchanged()? {
            return Ok(None);
        }
        pair.call1((uid, conn.getattr("id")?, &model))?;
    }
    let mut preview = py.None().into_bound(py);
    if conn.getattr("cleaner")?.is_truthy()? {
        if !unchanged()? {
            return Err(PyErr::from_value(cleaner.call_method1(
                "refused",
                ("Модель диалога изменилась: проверьте запрос ещё раз",),
            )?));
        }
        let request = messages.call1((uid, chat, body, files, &model, &conn))?;
        preview = cleaner.call_method1(
            "take",
            (
                body.getattr("cleaner_ticket")?,
                &conn,
                chat,
                &model,
                request,
            ),
        )?;
        if preview.getattr("route")?.eq("local")? {
            model = preview.getattr("local_model")?;
            limit = options
                .call1((&conn, "chat", &model))?
                .call_method1("get", ("context_window",))?;
        }
    }
    let via = if conn.getattr("proxied")?.is_truthy()? {
        "server"
    } else {
        "browser"
    };
    Ok(Some((preview, model, limit, via).into_bound_py_any(py)?))
}

#[pyfunction]
pub(super) fn turn_verify_request<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    fresh: &Obj<'py>,
    conn: &Obj<'py>,
    body: &Obj<'py>,
    files: &Obj<'py>,
    handlers: Five<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let (connection, admit, trusted, free, target) = handlers;
    if dialog_model_changed(fresh, row, false)?
        || !connection
            .call1((uid, fresh.get_item("connection_id")?))?
            .eq(conn)?
    {
        return "changed".into_bound_py_any(py);
    }
    admit.call1((
        uid,
        conn,
        fresh.get_item("model")?,
        fresh.get_item("mcp_ids")?,
    ))?;
    if fresh.get_item("protected_used")?.is_truthy()? && !trusted.call1((conn,))?.is_truthy()? {
        return "protected".into_bound_py_any(py);
    }
    let files = if files.is_truthy()? {
        uploads(uid, fresh, conn, body, &free)?
    } else {
        files.clone()
    };
    let edit = target.call1((fresh.get_item("id")?, body))?;
    if !edit.is_none()
        && (!fresh
            .get_item("connection_id")?
            .eq(row.get_item("connection_id")?)?
            || !fresh.get_item("model")?.eq(row.get_item("model")?)?)
    {
        return "edit_stale".into_bound_py_any(py);
    }
    (edit, files).into_bound_py_any(py)
}

#[pyfunction]
fn turn_accept_user<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    message: Four<'py>,
    target: Four<'py>,
    approval: (bool, Obj<'py>),
    handlers: Four<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let py = chat.py();
    let (edit, content, mark, files) = message;
    let (conn, via, model, now) = target;
    let (check, mut endpoint) = approval;
    let (write, variant, recipient, transcript) = handlers;
    let mcp = conn.is_none();
    accept_message(
        db,
        chat,
        body,
        mcp,
        || write.call1((chat, body, edit, content, mark, via, &model, now, files)),
        || variant.call1((chat,)),
        || {
            if !check {
                return Ok((false, py.None().into_bound(py)));
            }
            if !mcp {
                endpoint = recipient.call1((&conn, &model))?;
            }
            let kwargs = obj!(py,"confirmed"=>body.getattr("external_ok")?);
            let reply = transcript.call((chat, endpoint, &model), Some(&kwargs))?;
            Ok((reply.get_item(0)?.is_truthy()?, reply.get_item(1)?))
        },
    )
}

pub(super) fn accept_message<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    mcp: bool,
    write: impl FnOnce() -> PyResult<Obj<'py>>,
    variant: impl Fn() -> PyResult<Obj<'py>>,
    approval: impl FnOnce() -> PyResult<(bool, Obj<'py>)>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    if !mcp {
        dialog_expire_browser(db, chat)?;
    }
    // Повтор ответа API наследует согласие именно от заменяемого варианта.
    let mid = if !body.getattr("regenerate")?.is_truthy()? {
        Some(write()?)
    } else if mcp {
        Some(variant()?)
    } else {
        None
    };
    let (required, consent) = approval()?;
    if required {
        return Ok(None);
    }
    let mid = match mid {
        Some(value) => value,
        None => variant()?,
    };
    Ok(Some((mid, consent)))
}

#[pyfunction]
pub(super) fn turn_mcp_uploads<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    item: &Obj<'py>,
    model_tool: &Obj<'py>,
    chat: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let (controls, web, sources) = handlers;
    let id = row.get_item("id")?;
    let history = chat.call_method1("_attachments", (&id,))?;
    let edit = chat.call_method1("_edit_target", (&id, body))?;
    if !edit.is_none() {
        let kept = chat.call_method1("_edit_files", (body.getattr("edit")?, &history))?;
        history.set_item(edit.get_item("id")?, kept)?;
    }
    chat.call_method1("_check_mcp_history", (model_tool, &history))?;
    let endpoint = chat.call_method1("_mcp_chat_endpoint", (item,))?;
    let enabled = controls
        .call1((model_tool,))?
        .get_item("mcp_ok")?
        .is_truthy()?;
    let protected =
        row.get_item("protected_used")?.is_truthy()? || item.get_item("protected")?.is_truthy()?;
    let (kinds, ids) = turn_source_tools(
        uid,
        row,
        &py.None().into_bound(py),
        enabled,
        &protected.into_bound_py_any(py)?,
        &web,
        &sources,
    )?;
    let files = if body.getattr("regenerate")?.is_truthy()? {
        PyList::empty(py).into_any()
    } else {
        chat.call_method(
            "_free_attachments",
            (uid, body.getattr("attachment_ids")?),
            Some(&obj!(py,"protected"=>protected)),
        )?
    };
    let saved = if edit.is_none() {
        PyList::empty(py).into_any()
    } else {
        history.call_method1("get", (edit.get_item("id")?, PyList::empty(py)))?
    };
    chat.call_method1("_validate_turn", (body, &files, saved))?;
    let attached = files.is_truthy()? || history.is_truthy()?;
    (edit, files, attached, endpoint, protected, kinds, ids).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn turn_pending_input<'py>(
    db: &Obj<'py>,
    ident: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    rules: (Obj<'py>, Obj<'py>, f64),
    handlers: (Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (actions, now, ttl) = rules;
    let (expire, read) = handlers;
    let pending = dialog_pending_card(db, ident, chat)?;
    let action = body.getattr("action")?;
    match pending_status(&pending, &action, actions.cast()?, &now, ttl)? {
        "invalid" => return "invalid".into_bound_py_any(py),
        "open" => {}
        status => {
            if status == "expired" {
                expire.call1((pending,))?;
            }
            return Ok(py.None().into_bound(py));
        }
    }
    let payload = read.call1((&pending,))?;
    if payload.is_none() {
        return Ok(payload);
    }
    let answer = if action.eq("answer")? {
        let Some(answer) = pending_answer(&payload.get_item("view")?, &body.getattr("answer")?)?
        else {
            return "choice".into_bound_py_any(py);
        };
        Some(answer)
    } else {
        None
    };
    (pending, payload, answer).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn turn_pending_current<'py>(
    uid: &Obj<'py>,
    fresh: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    handlers: Four<'py>,
) -> PyResult<bool> {
    let py = uid.py();
    let (pair, token, changed, refused) = handlers;
    if dialog_model_changed(fresh, row, false)? {
        return Ok(false);
    }
    if !conn.is_none() {
        if conn.getattr("shared")?.is_truthy()? {
            pair.call1((uid, conn.getattr("id")?, row.get_item("model")?))?;
        }
        if let Err(e) = token.call1((conn,)) {
            if e.matches(py, &changed)? {
                return Ok(false);
            }
            if !e.matches(py, &refused)? {
                return Err(e);
            }
        }
    }
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(turn_current_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(turn_dialog_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(turn_current_route, m)?)?;
    m.add_function(wrap_pyfunction!(turn_verify_request, m)?)?;
    m.add_function(wrap_pyfunction!(turn_accept_user, m)?)?;
    m.add_function(wrap_pyfunction!(turn_mcp_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(turn_pending_input, m)?)?;
    m.add_function(wrap_pyfunction!(turn_pending_current, m)?)?;

    Ok(())
}
