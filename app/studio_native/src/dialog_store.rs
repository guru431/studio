//! Изменение диалога и запись ходов API и MCP на том же соединении, что и проверки доступа.
use crate::dialog_delivery::dialog_variant_choice;
use crate::dialog_mutations::{
    dialog_answer_writes, dialog_delete_query, dialog_finish_query, dialog_move_query,
    dialog_user_writes, dialog_variant_writes,
};
use crate::dialog_turns::dialog_title;
use crate::sqlite::{Db, Obj, apply};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Metrics<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn execute<'py>(db: &Obj<'py>, query: Obj<'py>) -> PyResult<Obj<'py>> {
    db.call_method1("execute", query.cast_into::<PyTuple>()?)
}

#[pyfunction]
pub(super) fn dialog_invalidate_summary<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    created: &Obj<'py>,
    rowid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chats SET summary = NULL, summary_upto = NULL, summary_at = NULL WHERE id = ? \
           AND summary_upto IS NOT NULL AND NOT EXISTS (SELECT 1 FROM messages m WHERE \
           m.id = chats.summary_upto AND m.chat_id = chats.id AND (m.created, m.rowid) < (?, ?))",
        (chat, created, rowid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_start_variant<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    user: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if user.is_none() {
        return Ok(None);
    }
    dialog_invalidate_summary(
        db,
        chat,
        &user.get_item("created")?,
        &user.get_item("rowid")?,
    )?;
    apply(db, dialog_variant_writes(chat, user)?)?;
    Ok(Some(user.get_item("id")?))
}

#[pyfunction]
pub(super) fn dialog_choose_variant<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    user: &Obj<'py>,
) -> PyResult<bool> {
    let Some(queries) = dialog_variant_choice(chat, message, user)? else {
        return Ok(false);
    };
    if execute(db, queries.get_item(0)?)?
        .call_method0("fetchone")?
        .is_none()
    {
        return Ok(false);
    }
    execute(db, queries.get_item(1)?)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn dialog_write_user<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    target: Triple<'py>,
    payload: Pair<'py>,
    route: Pair<'py>,
    now: &Obj<'py>,
    attachments: &List<'py>,
) -> PyResult<bool> {
    let (mid, edit, removed) = target;
    let (content, mark) = payload;
    let changes = if edit.is_none() {
        None
    } else {
        dialog_invalidate_summary(
            db,
            chat,
            &edit.get_item("created")?,
            &edit.get_item("rowid")?,
        )?;
        Some((edit, removed))
    };
    apply(
        db,
        dialog_user_writes(chat, &mid, &content, &mark, route, now, changes)?,
    )?;
    if attachments.is_empty() {
        return Ok(true);
    }
    let args = PyList::empty(db.py());
    for entry in attachments {
        args.append((&mid, entry.get_item("id")?))?;
    }
    let cursor = db.call_method1(
        "executemany",
        (
            "UPDATE attachments SET message_id = ? WHERE id = ? AND message_id IS NULL",
            &args,
        ),
    )?;
    cursor.getattr("rowcount")?.eq(args.len())
}

#[pyfunction]
pub(super) fn dialog_remove_turn<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    target: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    let created = target.get_item("created")?;
    let rowid = target.get_item("rowid")?;
    let following = db.one(
        "SELECT created, rowid FROM messages WHERE chat_id = ? AND role = 'user' \
                        AND (created, rowid) > (?, ?) ORDER BY created, rowid LIMIT 1",
        (chat, &created, &rowid),
    )?;
    dialog_invalidate_summary(db, chat, &created, &rowid)?;
    let start = (created, rowid).into_pyobject(db.py())?;
    let (sql, args) = dialog_delete_query(chat, &start, &following)?;
    db.run(&sql, args)?;
    db.run(
        "UPDATE chats SET updated = ? WHERE id = ?",
        (now.call0()?, chat),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_save_turn<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    title_fields: (Obj<'py>, usize, Obj<'py>),
    messages: Pair<'py>,
    route: Pair<'py>,
    metadata: Triple<'py>,
) -> PyResult<()> {
    let (mark, maximum, fingerprint) = title_fields;
    let (now, consent, protected) = metadata;
    let title = dialog_title(&row.get_item("title")?, body, &mark, maximum)?
        .unwrap_or_else(|| db.py().None().into_bound(db.py()));
    let request_id = body.getattr("request_id")?;
    let receipt = if request_id.is_none() {
        None
    } else {
        let value = if fingerprint.is_none() {
            turn_fingerprint(body)?
        } else {
            fingerprint.call1((body,))?
        };
        Some((request_id, value))
    };
    apply(
        db,
        dialog_answer_writes(
            &row.get_item("id")?,
            messages,
            route,
            &now,
            &consent,
            (title, protected),
            receipt,
        )?,
    )
}

// Подтверждение и одноразовый билет Cleaner не меняют идентичность сообщения.
fn turn_fingerprint<'py>(body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let encoded = crate::dialog_rows::turn_signature(body)?.call_method0("encode")?;
    Ok(PyString::new(body.py(), &crate::digests::sha256_hex(&encoded)?).into_any())
}

#[pyfunction]
pub(super) fn dialog_receipt<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    request_id: &Obj<'py>,
    body: &Obj<'py>,
    fingerprint: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    checked_receipt(db, chat, request_id, || {
        if body.is_none() {
            Ok(None)
        } else if fingerprint.is_none() {
            turn_fingerprint(body).map(Some)
        } else {
            fingerprint.call1((body,)).map(Some)
        }
    })
}

pub(super) fn checked_receipt<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    request_id: &Obj<'py>,
    fingerprint: impl FnOnce() -> PyResult<Option<Obj<'py>>>,
) -> PyResult<Option<Obj<'py>>> {
    if request_id.is_none() {
        return Ok(None);
    }
    let py = db.py();
    let receipt = db.one(
        "SELECT * FROM chat_turn_requests WHERE chat_id=? AND request_id=?",
        (chat, request_id),
    )?;
    if receipt.is_none() {
        return Ok(None);
    }
    if let Some(signature) = fingerprint()? {
        if !receipt.get_item("fingerprint")?.eq(signature)? {
            return Ok(Some(PyString::new(py, "request_conflict").into_any()));
        }
    }
    let mid = receipt.get_item("assistant_message_id")?;
    if db
        .one(
            "SELECT 1 FROM messages WHERE id=? AND chat_id=? AND unchosen = 0",
            (&mid, chat),
        )?
        .is_none()
    {
        return Ok(Some(PyString::new(py, "request_gone").into_any()));
    }
    Ok(Some(obj!(py,"user_message_id"=>receipt.get_item("user_message_id")?,"assistant_message_id"=>mid).into_any()))
}

#[pyfunction]
pub(super) fn dialog_finalize<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    mid: &Obj<'py>,
    answer: Triple<'py>,
    thought: Pair<'py>,
    metrics: Metrics<'py>,
    now: &Obj<'py>,
) -> PyResult<bool> {
    let (content, status, error) = answer;
    let query = dialog_finish_query(mid, &content, &status, thought, &error, metrics)?;
    let done = execute(db, query)?.getattr("rowcount")?.eq(1)?;
    if done {
        db.run(
            "UPDATE chats SET updated = ? WHERE id = ?",
            (now.call0()?, chat),
        )?;
    }
    Ok(done)
}

#[pyfunction]
pub(crate) fn dialog_stream_limit<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    limit: usize,
) -> PyResult<bool> {
    db.one(
        "SELECT COUNT(*) FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = ? \
            AND m.via = 'server' AND m.status = 'streaming'",
        (uid,),
    )?
    .get_item(0)?
    .ge(limit)
}

#[pyfunction]
pub(super) fn dialog_stop_unstarted<'py>(
    db: &Obj<'py>,
    chats: &Obj<'py>,
    message_id: &Obj<'py>,
    streams: &Obj<'py>,
    finish: &Obj<'py>,
) -> PyResult<()> {
    for chat in chats.try_iter()? {
        let chat = chat?;
        let rows = db.all(
            "SELECT id FROM messages WHERE chat_id = ? AND via = 'server' AND status = 'streaming'",
            (&chat,),
        )?;
        for row in rows.try_iter()? {
            let mid = row?.get_item("id")?;
            if !streams.contains(&mid)? && (message_id.is_none() || mid.eq(message_id)?) {
                finish.call1((mid, &chat, "", "stopped"))?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_move_chats<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    source: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    trusted: &Obj<'py>,
    present: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let rows = db.all(
        "SELECT id, mcp_ids, protected_used FROM chats WHERE user_id = ? AND deleted IS NULL \
                    AND mcp_model_sid IS NULL AND connection_id IS ?",
        (uid, source),
    )?;
    let (result, query) = dialog_move_query(
        uid,
        conn,
        model,
        rows.cast::<PyList>()?,
        trusted.call1((conn,))?.is_truthy()?,
        present,
    )?;
    if let Some((sql, args)) = query {
        db.run(&sql, args)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn dialog_purge_media<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let media = PySet::empty(db.py())?;
    let rows=db.run("SELECT a.media_id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ? \
                    UNION SELECT media_id FROM chat_media WHERE chat_id = ?",(chat,chat))?;
    for row in rows.try_iter()? {
        media.add(row?.get_item("media_id")?)?;
    }
    db.run(
        "DELETE FROM chats WHERE id = ? AND user_id = ?",
        (chat, uid),
    )?;
    Ok(media)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_invalidate_summary, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_start_variant, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_choose_variant, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_write_user, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_remove_turn, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_save_turn, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_finalize, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_stream_limit, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_stop_unstarted, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_move_chats, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_purge_media, m)?)?;
    Ok(())
}
