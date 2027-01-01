//! Запросы к уже открытому чату. Проверки доступа, активности и изменение
//! истории выполняются подряд. После запроса Cleaner доступ проверяется заново.
use super::{db, uid};
use crate::async_task::{Task, Value};
use crate::chat_cleaner::{chat_cleaner_copy, chat_cleaner_input};
use crate::chat_submission::rejected;
use crate::conversation::edited_files;
use crate::dialog_messages::{
    dialog_browser_heartbeat, dialog_cleaner_request, dialog_user_message,
};
use crate::dialog_mutations::dialog_streams;
use crate::dialog_state::dialog_active_ids;
use crate::dialog_store::{dialog_choose_variant, dialog_receipt, dialog_remove_turn};
use crate::sqlite::{Obj, write};
use crate::turn_start::turn_edit_target;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

fn empty(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("chat")?
        .call_method("Response", (), Some(&obj!(py,"status_code"=>204)))
}

fn stale(py: Python<'_>) -> PyResult<PyErr> {
    rejected(
        py.import("chat")?.as_any(),
        409,
        "edit_stale",
        "диалог изменился — откройте сообщение заново",
    )
}

fn gone(py: Python<'_>, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(
        py.import("chat")?.call_method1("_gone", (message,))?,
    ))
}

#[pyfunction]
fn chat_user_turn<'py>(chat: &Obj<'py>, message: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = chat.py();
    let row = dialog_user_message(&db(py)?, chat, message)?;
    if row.is_none() {
        return Err(gone(py, "такого сообщения нет")?);
    }
    Ok(row)
}

#[pyfunction]
fn chat_edit_target<'py>(chat: &Obj<'py>, body: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = chat.py();
    let app = py.import("chat")?;
    let Some(target) = turn_edit_target(&db(py)?, chat, body, &app.getattr("_user_turn")?)? else {
        return Ok(None);
    };
    if target.eq("invalid")? {
        return Err(rejected(
            &app,
            422,
            "invalid",
            "нельзя одновременно изменить ход и повторить ответ",
        )?);
    }
    if target.eq("stale")? {
        return Err(stale(py)?);
    }
    Ok(Some(target))
}

#[pyfunction]
fn chat_edit_files<'py>(edit: &Obj<'py>, history: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = edit.py();
    let files = history.call_method1("get", (edit.getattr("id")?, PyList::empty(py)))?;
    let removed = edit
        .getattr("remove_attachment_ids")?
        .extract::<Vec<String>>()?;
    match edited_files(files.cast()?, removed.into_iter().collect())? {
        Some(kept) => Ok(kept),
        None => Err(stale(py)?),
    }
}

#[pyfunction]
fn chat_delete_turn<'py>(
    request: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = chat.py();
    let app = py.import("chat")?;
    app.call_method1("_chat_row", (uid(request)?, chat))?;
    app.call_method1("_busy", (chat,))?;
    let target = chat_user_turn(chat, message)?;
    let conn = db(py)?;
    write(&conn, false, || {
        dialog_remove_turn(&conn, chat, &target, &py.import("clock")?.getattr("NOW")?)
    })?;
    empty(py)
}

#[pyfunction]
fn chat_cleaner_exchange(request: Value, chat: Value, body: Value, preview: bool) -> Task {
    Task::new(move |io| async move {
        let user = Python::attach(|py| uid(request.bind(py)).map(Bound::unbind))?;
        let reply = io
            .wait(|py| {
                let client = py.import("chat")?.getattr("cleaner")?;
                let (user, chat, body) = (user.bind(py), chat.bind(py), body.bind(py));
                if preview {
                    let (conn, model, messages, rules) =
                        chat_cleaner_input(&db(py)?, user, chat, body)?;
                    let opts = obj!(py,"local"=>body.getattr("cleaner_local")?);
                    client.call_method(
                        "prepare",
                        (conn, "chat", chat, model, messages, rules),
                        Some(&opts),
                    )
                } else {
                    let (conn, text) =
                        chat_cleaner_copy(&db(py)?, user, chat, &body.getattr("message_id")?)?;
                    client.call_method1("redact", (conn, "chat", chat, text))
                }
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("chat")?;
            app.getattr("operations")?.call_method1("check", (&user,))?;
            app.call_method1(
                "unprotected",
                (app.call_method1("_chat_row", (user, chat))?,),
            )?;
            let result = if preview {
                let (preview, shown): (Obj<'_>, Bound<'_, PyDict>) = reply.bind(py).extract()?;
                let ticket = app
                    .getattr("cleaner")?
                    .call_method1("remember", (preview,))?;
                let result = obj!(py,"ticket"=>ticket);
                result.update(shown.as_mapping())?;
                result
            } else {
                obj!(py,"text"=>reply)
            };
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn chat_cleaner_sent(request: Value, chat: Value, message: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("chat")?;
            let user = request.bind(py).getattr("state")?.getattr("user")?;
            app.call_method1("_chat_row", (user.getattr("id")?, &chat))?;
            let row = dialog_cleaner_request(&db(py)?, message.bind(py), chat.bind(py))?;
            if row.is_none() || !row.get_item("cleaner_request")?.is_truthy()? {
                return Err(gone(py, "такого сообщения нет")?);
            }
            let options = obj!(py,"admin"=>user.getattr("is_admin")?.is_truthy()?);
            app.getattr("cleaner_route")?.call_method(
                "sent",
                (row.get_item("cleaner_request")?,),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn chat_read_summary<'py>(request: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = chat.py();
    let row = py
        .import("chat")?
        .call_method1("_chat_row", (uid(request)?, chat))?;
    let text = row.get_item("summary")?;
    if text.is_none() {
        return Err(gone(py, "пересказа нет")?);
    }
    Ok(obj!(py,"text"=>text))
}

#[pyfunction]
pub(crate) fn chat_turn_receipt<'py>(
    chat: &Obj<'py>,
    id: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = chat.py();
    let Some(receipt) = dialog_receipt(&db(py)?, chat, id, body, &py.None().into_bound(py))? else {
        return Ok(None);
    };
    if receipt.eq("request_conflict")? {
        return Err(rejected(
            py.import("chat_records")?.as_any(),
            409,
            "request_conflict",
            "Эта отправка уже содержит другое сообщение",
        )?);
    }
    if receipt.eq("request_gone")? {
        return Err(rejected(
            py.import("chat_records")?.as_any(),
            409,
            "request_gone",
            "Ответ этой отправки уже заменён или удалён",
        )?);
    }
    Ok(Some(receipt))
}

#[pyfunction]
fn chat_check_receipt<'py>(
    request: &Obj<'py>,
    chat: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = chat.py();
    py.import("chat")?
        .call_method1("_chat_row", (uid(request)?, chat))?;
    let receipt = chat_turn_receipt(chat, id, &py.None().into_bound(py))?;
    let reply = obj!(py,"accepted"=>receipt.is_some());
    if let Some(fields) = receipt {
        reply.update(fields.cast()?)?;
    }
    Ok(reply)
}

#[pyfunction]
fn chat_choose_variant<'py>(
    request: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = chat.py();
    let app = py.import("chat")?;
    app.call_method1("_chat_row", (uid(request)?, chat))?;
    app.call_method1("_busy", (chat,))?;
    let last = app.call_method1("_last_user", (chat,))?;
    if !dialog_choose_variant(&db(py)?, chat, message, &last)? {
        return Err(rejected(&app, 409, "state", "этот ответ уже не выбрать")?);
    }
    empty(py)
}

#[pyfunction]
fn chat_answer_alive<'py>(
    request: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = chat.py();
    let app = py.import("chat")?;
    app.call_method1("_chat_row", (uid(request)?, chat))?;
    if dialog_browser_heartbeat(
        &db(py)?,
        &py.import("clock")?.call_method0("NOW")?,
        message,
        chat,
    )? != 1
    {
        return Err(rejected(&app, 409, "state", "этот ответ уже не идёт")?);
    }
    empty(py)
}

#[pyfunction]
fn chat_stop_turn(request: Value, chat: Value, message: Value, waiting: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("chat")?;
            let chat = chat.bind(py);
            let uid = uid(request.bind(py))?;
            if waiting {
                app.call_method1("_chat_row", (uid, chat))?;
            } else {
                app.call_method("_chat_row", (uid, chat), Some(&obj!(py,"write"=>false)))?;
                app.call_method1("_stop_unstarted", (PySet::new(py, [chat])?, &message))?;
            }
            let streams = dialog_streams(
                app.getattr("STREAMS")?.cast()?,
                chat,
                &py.None().into_bound(py),
                message.bind(py),
                waiting,
            )?;
            if waiting && streams.is_empty() {
                return Err(rejected(&app, 409, "state", "ответ уже не ждёт карту")?);
            }
            app.call_method1("_cancel", (streams,))
        })
        .await?;
        Python::attach(|py| empty(py).map(Bound::unbind))
    })
}

#[pyfunction]
fn chat_stop_user(user: i64) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("chat_context")?;
            app.getattr("cleaner")?.call_method1("forget", (user,))?;
            let chats = dialog_active_ids(&db(py)?, user)?;
            app.call_method1("_stop_unstarted", (chats,))?;
            let none = py.None().into_bound(py);
            let streams = dialog_streams(
                app.getattr("STREAMS")?.cast()?,
                &none,
                user.into_pyobject(py)?.as_any(),
                &none,
                false,
            )?;
            app.call_method1("_cancel", (streams,))
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_user_turn, m)?)?;
    m.add_function(wrap_pyfunction!(chat_edit_target, m)?)?;
    m.add_function(wrap_pyfunction!(chat_edit_files, m)?)?;
    m.add_function(wrap_pyfunction!(chat_delete_turn, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cleaner_exchange, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cleaner_sent, m)?)?;
    m.add_function(wrap_pyfunction!(chat_read_summary, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_check_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_choose_variant, m)?)?;
    m.add_function(wrap_pyfunction!(chat_answer_alive, m)?)?;
    m.add_function(wrap_pyfunction!(chat_stop_turn, m)?)?;
    m.add_function(wrap_pyfunction!(chat_stop_user, m)?)?;
    Ok(())
}
