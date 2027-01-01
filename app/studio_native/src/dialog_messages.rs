//! Сохранение ответа браузера, паузы и источники сообщений.
use crate::dialog_turns::browser_answer;
use crate::share_activity::pending_cards;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

#[pyfunction]
pub(super) fn dialog_user_message<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT rowid, * FROM messages WHERE chat_id = ? AND id = ? AND role = 'user'",
        (chat, message),
    )
}

#[pyfunction]
pub(super) fn dialog_message<'py>(
    db: &Obj<'py>,
    message: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM messages WHERE id = ? AND chat_id = ?",
        (message, chat),
    )
}

#[pyfunction]
pub(super) fn dialog_expire_browser<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE messages SET status = 'error' WHERE chat_id = ? AND via = 'browser' AND status = \
        'streaming'",
        (chat,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_answer_sources<'py>(
    db: &Obj<'py>,
    tools: &Obj<'py>,
    answer: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE messages SET tools = ? WHERE id = ? AND status = 'streaming'",
        (tools, answer),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_answer_status<'py>(db: &Obj<'py>, answer: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT m.status FROM messages m JOIN chats c ON c.id = m.chat_id WHERE m.id = ? AND \
        c.deleted IS NULL",
        (answer,),
    )
}

#[pyfunction]
pub(super) fn dialog_browser_status<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Option<&'static str>> {
    let row = db.one(
        "SELECT role, status, via, content FROM messages WHERE id = ? AND chat_id = ?",
        (message, chat),
    )?;
    if row.is_none() {
        Ok(None)
    } else {
        Ok(Some(browser_answer(&row, body)?))
    }
}

#[pyfunction]
pub(super) fn dialog_open_cards<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    now: &Obj<'py>,
    ttl: f64,
    expire: &Obj<'py>,
    payload: &Obj<'py>,
    fields: Vec<String>,
) -> PyResult<Bound<'py, PyDict>> {
    let rows = db.all(
        "SELECT id, message_id, kind, view, created FROM chat_pending \
        WHERE chat_id = ? AND resolved IS NULL",
        (chat,),
    )?;
    pending_cards(&rows, now, ttl, expire, payload, fields)
}

#[pyfunction]
pub(super) fn dialog_expire_card<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    now: &Obj<'py>,
    resolve: &str,
    unanswer: &Obj<'py>,
) -> PyResult<()> {
    let cursor=db.run(&format!("UPDATE chat_pending SET {resolve}, outcome = 'expired' WHERE id = ? AND resolved IS NULL"),
                       (now,row.get_item("id")?))?;
    if cursor.getattr("rowcount")?.eq(1)? {
        unanswer.call1((row.get_item("message_id")?,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_request_text<'py>(db: &Obj<'py>, task: &Obj<'py>) -> PyResult<Obj<'py>> {
    let empty = PyString::new(db.py(), "").into_any();
    let field = |key| match task.getattr(key) {
        Err(e) if e.is_instance_of::<pyo3::exceptions::PyAttributeError>(db.py()) => {
            Ok(empty.clone())
        }
        other => other,
    };
    let text = field("user_text")?;
    let mid = field("user_message_id")?;
    if mid.is_truthy()? {
        let row = db.one(
            "SELECT content FROM messages WHERE id = ? AND chat_id = ? AND role = 'user'",
            (mid, task.getattr("chat_id")?),
        )?;
        return if row.is_truthy()? {
            row.get_item(0)
        } else {
            Ok(empty)
        };
    }
    Ok(text)
}

#[pyfunction]
pub(super) fn dialog_cleaner_request<'py>(
    db: &Obj<'py>,
    message: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT cleaner_request FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant'",
        (message, chat),
    )
}

#[pyfunction]
pub(super) fn dialog_browser_heartbeat<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    message: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "UPDATE messages SET alive_at = ? WHERE id = ? AND chat_id = ? AND role = 'assistant' AND \
        via = 'browser' AND status = 'streaming'",
        (now, message, chat),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_pending_card<'py>(
    db: &Obj<'py>,
    pending: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM chat_pending WHERE id = ? AND chat_id = ?",
        (pending, chat),
    )
}

#[pyfunction]
pub(super) fn dialog_visible<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM chats WHERE id = ? AND deleted IS NULL",
        (chat,),
    )
}

#[pyfunction]
pub(super) fn dialog_document_titles<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT name FROM attachments WHERE user_id=? AND message_id=? AND kind='document'",
        (uid, message),
    )
}

#[pyfunction]
pub(super) fn dialog_message_sources<'py>(
    db: &Obj<'py>,
    message: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT tools FROM messages WHERE id = ? AND chat_id = ?",
        (message, chat),
    )
}

#[pyfunction]
pub(super) fn dialog_recent_skill<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT skill FROM messages WHERE chat_id = ? AND unchosen = 0 AND skill IS NOT NULL ORDER \
        BY created DESC, rowid DESC LIMIT 1",
        (chat,),
    )
}

#[pyfunction]
pub(super) fn dialog_update_todo<'py>(
    db: &Obj<'py>,
    todo: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE messages SET todo = ? WHERE id = ? AND status = 'streaming'",
        (todo, message),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_has_answer<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0 AND status \
        IN ('done', 'stopped') AND content <> '' LIMIT 1",
        (chat,),
    )
}

#[pyfunction]
pub(super) fn dialog_latest_choice<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0 ORDER BY created DESC, rowid \
        DESC LIMIT 1",
        (chat,),
    )
}

#[pyfunction]
pub(super) fn dialog_new_transcript<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    consent: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM messages m JOIN attachments a ON a.message_id = m.id WHERE m.chat_id = ? AND \
        a.source_transcript_id IS NOT NULL AND (? IS NULL OR m.created > ?) LIMIT 1",
        (chat, consent, consent),
    )
}

#[pyfunction]
pub(super) fn dialog_route_attachments<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE attachments SET cleaner_used = 1 WHERE cleaner_used = 0 AND message_id IN (SELECT id \
        FROM messages WHERE chat_id = ?)",
        (chat,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_recover_streams<'py>(db: &Obj<'py>, interrupted: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "UPDATE messages SET status = 'error', content = content || ? WHERE status = 'streaming' AND \
        via = 'server'",
        (interrupted,),
    )?.getattr("rowcount")?.extract()
}

#[pyfunction]
pub(super) fn dialog_before_turn<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    created: &Obj<'py>,
    rowid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0 AND (created, rowid) < (?, ?) \
        ORDER BY created DESC, rowid DESC LIMIT 1",
        (chat, created, rowid),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_user_message, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_message, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_expire_browser, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_answer_sources, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_answer_status, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_browser_status, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_open_cards, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_expire_card, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_request_text, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_cleaner_request, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_browser_heartbeat, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pending_card, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_visible, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_document_titles, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_message_sources, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_recent_skill, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_update_todo, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_has_answer, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_latest_choice, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_new_transcript, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_route_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_recover_streams, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_before_turn, m)?)?;
    Ok(())
}
