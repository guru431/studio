//! Копирование истории по границе хода и операции над ранее проверенными публичными снимками.
use crate::chat_submission::rejected;
use crate::dialog_exports::{dialog_copy_ids, dialog_copy_queries};
use crate::dialog_queries::{fork_bindings, fork_dialog_values, fork_drafts};
use crate::dialog_rows::{draft_files, fork_references};
use crate::dialog_uploads::dialog_unread_uploads;
use crate::share_activity::{share_view_writes, share_visitor_query, share_writes};
use crate::sqlite::{Db, Obj, apply, write};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Snapshot<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Draft<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type NewLink<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn dialog_draft_copies<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    message: &Obj<'py>,
    expected: &Obj<'py>,
    columns: Vec<String>,
    handlers: Draft<'py>,
) -> PyResult<Obj<'py>> {
    let (pending, now, new_id, card) = handlers;
    let py = db.py();
    let rows=db.all("SELECT * FROM attachments WHERE user_id = ? AND message_id = ? ORDER BY created, rowid",(uid,message))?.cast_into::<PyList>()?;
    let Some(unread) = draft_files(&rows, expected)? else {
        return Ok(PyString::new(py, "edit_stale").into_any());
    };
    if !unread.is_empty() && pending.call1((uid, unread))?.is_truthy()? {
        return Ok(PyString::new(py, "not_ready").into_any());
    }
    let stamp = now.call0()?;
    let ids = PyList::empty(py);
    for _ in 0..rows.len() {
        ids.append(new_id.call0()?.getattr("hex")?)?;
    }
    let (draft, values) = fork_drafts(&rows, &ids, uid, &stamp, columns.clone())?;
    let none = py.None().into_bound(py);
    let (_, insert) = dialog_copy_queries(columns, &none, &none)?;
    db.batch(&insert, values)?;
    let result = PyList::empty(py);
    for item in draft {
        result.append(card.call1((item,))?)?;
    }
    Ok(result.into_any())
}

#[pyfunction]
pub(super) fn dialog_fork_base<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    chat: &Obj<'py>,
    title: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    db.run("INSERT INTO chats(id, user_id, title, connection_id, model, mcp_model_sid, role_id, thinking, effort, mcp_ids, \
           mcp_off, mcp_tools_off, protected_used, web, created, updated, seen, project_id, sampling) \
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
           fork_dialog_values(uid,chat,row,title,now)?)?;
    db.run("INSERT INTO chat_kbs(chat_id, kb_id) SELECT ?, kb_id FROM chat_kbs WHERE chat_id = ? ORDER BY rowid",(chat,row.get_item("id")?))?;
    Ok(())
}

#[pyfunction]
fn dialog_fork_history<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    point: &Obj<'py>,
    new: &Obj<'py>,
    columns: (Vec<String>, Vec<String>),
    uuid: &Obj<'py>,
) -> PyResult<usize> {
    let (messages, attachments) = columns;
    let none = db.py().None().into_bound(db.py());
    let read = |query: Option<Obj<'py>>| {
        let query = query.ok_or_else(|| PyValueError::new_err("point"))?;
        db.call_method1("execute", query.cast_into::<PyTuple>()?)?
            .call_method0("fetchall")
    };
    let (query, insert) = dialog_copy_queries(messages.clone(), &row.get_item("id")?, point)?;
    let rows = read(query)?.cast_into::<PyList>()?;
    let ids = dialog_copy_ids(&rows, uuid)?;
    db.batch(&insert, fork_bindings(&rows, &ids, new, &none, messages)?)?;
    let summary = row.get_item("summary")?;
    if let Some(upto) = ids
        .get_item(row.get_item("summary_upto")?)?
        .filter(|_| !summary.is_none())
    {
        db.run(
            "UPDATE chats SET summary = ?, summary_upto = ?, summary_at = ? WHERE id = ?",
            (summary, upto, row.get_item("summary_at")?, new),
        )?;
    }
    if !ids.is_empty() {
        let (query, insert) = dialog_copy_queries(attachments.clone(), &ids, &none)?;
        let files = read(query)?;
        let mapping = dialog_copy_ids(&files, uuid)?;
        db.batch(
            &insert,
            fork_bindings(&files, &mapping, uid, &ids, attachments)?,
        )?;
        db.batch(
            "UPDATE messages SET tools = ? WHERE id = ?",
            fork_references(&rows, &ids, &mapping)?,
        )?;
    }
    Ok(rows.len())
}

fn check_cleaner(app: &Obj<'_>, uid: &Obj<'_>, row: &Obj<'_>) -> PyResult<()> {
    if app
        .call_method1("_through_cleaner", (uid, row.get_item("connection_id")?))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(
            app.getattr("cleaner_client")?
                .call_method1("refused", (app.getattr("CLEANER")?,))?,
        ));
    }
    Ok(())
}

/// Проверки источника и копирование выполняются без ожидания между чтением и записью.
/// При вставке нужна незапертая история, при ветвлении наследуется её защита.
#[pyfunction]
pub(super) fn dialog_branch<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat_id: &Obj<'py>,
    message: &Obj<'py>,
    expected: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let app = py.import("chat_fork")?;
    let chat = app.getattr("chat")?;
    let row = chat.call_method1("_chat_row", (uid, chat_id))?;
    let paste = !expected.is_none();
    if paste {
        chat.call_method1("unprotected", (&row,))?;
        check_cleaner(&app, uid, &row)?;
    }
    let target = chat.call_method1("_user_turn", (chat_id, message))?;
    if target.get_item("unchosen")?.is_truthy()? {
        return Err(PyErr::from_value(
            chat.call_method1("_gone", ("такого сообщения нет",))?,
        ));
    }
    if !paste {
        check_cleaner(&app, uid, &row)?;
        let unread = dialog_unread_uploads(db, chat_id, &target)?;
        if app
            .getattr("ocr")?
            .call_method1("pending", (uid, unread))?
            .is_truthy()?
        {
            return Err(rejected(
                &app,
                409,
                "not_ready",
                chat.getattr("NOT_READY")?,
            )?);
        }
    }
    app.getattr("operations")?.call_method1("check", (uid,))?;
    let (draft, branch) = write(db, false, || {
        let draft = app.call_method1(
            "_draft_attachments",
            (uid, target.get_item("id")?, expected),
        )?;
        if paste {
            return Ok((draft, None));
        }
        let new = app.call_method1("new_dialog", (uid, &row))?;
        let point = PyTuple::new(py, [target.get_item("created")?, target.get_item("rowid")?])?;
        let columns = (
            app.getattr("MESSAGE_COLUMNS")?.extract()?,
            app.getattr("ATTACHMENT_COLUMNS")?.extract()?,
        );
        let count = dialog_fork_history(
            db,
            uid,
            &row,
            &point,
            &new,
            columns,
            &app.getattr("uuid")?.getattr("uuid4")?,
        )?;
        Ok((draft, Some((new, count))))
    })?;
    let result = obj!(py, "attachments"=>draft);
    if let Some((new, count)) = branch {
        let prefix = PySlice::new(py, 0, 8, 1);
        app.getattr("log")?.call_method1(
            "info",
            (
                "чат %s: ветка %s, сообщений %d",
                chat_id.get_item(&prefix)?,
                new.get_item(prefix)?,
                count,
            ),
        )?;
        result.set_item("chat_id", new)?;
        result.set_item(
            "text",
            app.getattr("chat_skills")?
                .call_method1("human", (target,))?,
        )?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn dialog_finish_summary<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
    text: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let app = py.import("chat_continue")?;
    app.getattr("operations")?.call_method1("check", (uid,))?;
    // Во время ожидания итога чат могли удалить или пометить защищённым.
    let row = app.getattr("chat")?.call_method1("_chat_row", (uid, id))?;
    let new = write(db, false, || {
        app.getattr("chat_fork")?
            .call_method1("new_dialog", (uid, row))
    })?;
    let prefix = PySlice::new(py, 0, 8, 1);
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: диалог с итогом %s, знаков %d",
            id.get_item(&prefix)?,
            new.get_item(prefix)?,
            text.len()?,
        ),
    )?;
    Ok(obj!(py, "chat_id"=>new, "text"=>text))
}

#[pyfunction]
pub(super) fn share_seal_existing<'py>(
    db: &Obj<'py>,
    encrypt: &Obj<'py>,
    placeholder: &Obj<'py>,
) -> PyResult<usize> {
    let rows = db
        .all(
            "SELECT id, snapshot FROM chat_shares WHERE sealed IS NULL",
            (),
        )?
        .cast_into::<PyList>()?;
    if rows.is_empty() {
        return Ok(0);
    }
    let before = db
        .one("PRAGMA secure_delete", ())?
        .get_item(0)?
        .extract::<i64>()?;
    db.run("PRAGMA secure_delete = ON", ())?;
    let result = rows.iter().try_for_each(|row| -> PyResult<()> {
        db.run(
            "UPDATE chat_shares SET sealed = ?, snapshot = ? WHERE id = ? AND sealed IS NULL",
            (
                encrypt.call1((row.get_item("snapshot")?,))?,
                placeholder,
                row.get_item("id")?,
            ),
        )?;
        Ok(())
    });
    db.run(&format!("PRAGMA secure_delete = {before}"), ())?;
    result?;
    db.run("PRAGMA wal_checkpoint(TRUNCATE)", ())?;
    Ok(rows.len())
}

#[pyfunction]
pub(super) fn share_store_snapshot<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    share_id: &Obj<'py>,
    source: &Dict<'py>,
    current: &Obj<'py>,
    sealed: Snapshot<'py>,
    publication: (Option<NewLink<'py>>, Obj<'py>),
) -> PyResult<()> {
    let (new, files) = publication;
    let (_, writes, bindings) = share_writes(uid, share_id, source, current, sealed, new, &files)?;
    apply(db, writes)?;
    db.batch(
        "INSERT INTO chat_share_files(share_id,media_id) VALUES(?,?)",
        bindings,
    )
}

#[pyfunction]
pub(super) fn share_reserve_attempt<'py>(
    db: &Obj<'py>,
    now: f64,
    ip_hash: &Obj<'py>,
    limits: (f64, f64, usize, usize),
    lookup: &Obj<'py>,
    ticket: &Obj<'py>,
    digest: &Obj<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let (view, lock, attempts, pins) = limits;
    db.run("DELETE FROM chat_share_attempts WHERE until <= ?", (now,))?;
    db.run(
        "DELETE FROM chat_share_visitors WHERE expires <= ?",
        (now - view,),
    )?;
    let ip=db.one("INSERT INTO chat_share_attempts(ip_hash,attempts,until) VALUES(?,1,?) ON CONFLICT(ip_hash) \
                   DO UPDATE SET attempts = attempts + 1 RETURNING attempts",(ip_hash,now+lock))?;
    if ip.get_item(0)?.gt(attempts)? {
        return Ok(None);
    }
    let row = lookup.call1((digest.call1((ticket,))?,))?;
    let id = row.get_item("id")?;
    if row.get_item("attempt_until")?.le(now)? {
        db.run(
            "UPDATE chat_shares SET attempts = 0, attempt_until = ? WHERE id = ?",
            (now + lock, &id),
        )?;
    } else if row.get_item("attempts")?.ge(pins)? {
        return Ok(None);
    }
    // Резерв до передачи проверки PIN в поток ограничивает и одновременные открытия.
    let reserved = db
        .one(
            "UPDATE chat_shares SET attempts = attempts + 1 WHERE id = ? RETURNING attempts",
            (id,),
        )?
        .get_item(0)?;
    Ok(Some((row, reserved)))
}

#[pyfunction]
pub(super) fn share_release_attempt<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    ip_hash: &Obj<'py>,
    now: f64,
    view: f64,
    credentials: Option<Pair<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    if credentials.is_none() {
        db.run(
            "UPDATE chat_shares SET attempts = MAX(0, attempts - 1) WHERE id = ?",
            (sid,),
        )?;
    } else {
        db.run("UPDATE chat_shares SET attempts = MAX(0, attempts - 1), views = views + 1, viewed = ? WHERE id = ?",(now,sid))?;
    }
    db.run(
        "UPDATE chat_share_attempts SET attempts = MAX(0, attempts - 1) WHERE ip_hash = ?",
        (ip_hash,),
    )?;
    let Some((generate, digest)) = credentials else {
        return Ok(None);
    };
    let token = generate.call0()?;
    apply(
        db,
        share_view_writes(sid, &digest.call1((&token,))?, now, view)?,
    )?;
    Ok(Some(token))
}

#[pyfunction]
pub(super) fn share_read_visitor<'py>(
    db: &Obj<'py>,
    live: &str,
    digest: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (sql, args) = share_visitor_query(live, digest, now, false)?;
    let row = db.one(&sql, args)?;
    if row.is_none() {
        let (sql, args) = share_visitor_query(live, digest, now, true)?;
        if !db.one(&sql, args)?.is_none() {
            return Ok(PyString::new(db.py(), "expired").into_any());
        }
    }
    Ok(row)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_branch, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_finish_summary, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_draft_copies, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_fork_base, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_fork_history, m)?)?;
    m.add_function(wrap_pyfunction!(share_seal_existing, m)?)?;
    m.add_function(wrap_pyfunction!(share_store_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(share_reserve_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(share_release_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(share_read_visitor, m)?)?;
    Ok(())
}
