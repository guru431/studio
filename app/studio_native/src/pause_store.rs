//! Запись и продолжение пауз в той же транзакции, что и квитанция хода.
use crate::agent_json::json_decode;
use crate::dialog_store::dialog_stream_limit;
use crate::dialog_turns::pending_signature;
use crate::pending::expire_steps;
use crate::share_activity::{pending_prune, pending_targets};
use crate::sqlite::{Db, Obj};
use crate::turn::json;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn pending_save<'py>(
    db: &Obj<'py>,
    pid: &Obj<'py>,
    task: &Obj<'py>,
    kind: &Obj<'py>,
    payload: &Obj<'py>,
    view: &Dict<'py>,
    handlers: Triple<'py>,
) -> PyResult<()> {
    let (encrypt, now, waiting) = handlers;
    let seal = |data: &Obj<'py>| {
        encrypt
            .call1((json(data)?,))?
            .call_method1("decode", ("ascii",))
    };
    let sealed = seal(payload)?;
    let shown = seal(view)?;
    db.run(
        "INSERT INTO chat_pending(id, chat_id, message_id, kind, payload, view, created) \
            VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            pid,
            task.getattr("chat_id")?,
            task.getattr("message_id")?,
            kind,
            sealed,
            shown,
            now.call0()?,
        ),
    )?;
    task.call_method1("_step", (waiting.call1((kind, view))?,))?;
    task.setattr("paused", pid)?;
    task.setattr("fresh", true)?;
    let card = obj!(db.py(),"id"=>pid,"kind"=>kind);
    card.update(view.as_mapping())?;
    task.call_method1("put", ("pending", card))?;
    Ok(())
}

#[pyfunction]
pub(super) fn pending_unanswer<'py>(db: &Obj<'py>, mid: &Obj<'py>) -> PyResult<()> {
    let row = db.one("SELECT tools FROM messages WHERE id = ?", (mid,))?;
    if row.is_none() {
        return Ok(());
    }
    let raw = row.get_item("tools")?;
    if !raw.is_truthy()? {
        return Ok(());
    }
    let steps = json_decode(&raw)?;
    if let Some(done) = expire_steps(steps.cast::<PyList>()?)? {
        db.run(
            "UPDATE messages SET tools = ? WHERE id = ?",
            (json(&done)?, mid),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn pending_supersede<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    resolve: &str,
    now: &Obj<'py>,
) -> PyResult<()> {
    let rows = db.all(
        "SELECT id, message_id FROM chat_pending WHERE chat_id = ? AND resolved IS NULL",
        (chat,),
    )?;
    let sql = format!("UPDATE chat_pending SET {resolve}, outcome = 'superseded' WHERE id = ?");
    for row in rows.try_iter()? {
        let row = row?;
        db.run(&sql, (now.call0()?, row.get_item("id")?))?;
        pending_unanswer(db, &row.get_item("message_id")?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn pending_reopen<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    pending: &Obj<'py>,
    body: &Obj<'py>,
    resolve: &str,
    controls: (Obj<'py>, Obj<'py>, usize),
) -> PyResult<Option<Obj<'py>>> {
    let py = db.py();
    let (now, busy, limit) = controls;
    let pid = pending.get_item("id")?;
    let mid = pending.get_item("message_id")?;
    let sql =
        format!("UPDATE chat_pending SET {resolve}, outcome = ? WHERE id = ? AND resolved IS NULL");
    if !db
        .run(&sql, (now.call0()?, body.getattr("action")?, &pid))?
        .getattr("rowcount")?
        .eq(1)?
    {
        return Ok(None);
    }
    busy.call1((chat,))?;
    if dialog_stream_limit(db, uid, limit)? {
        return Ok(Some(PyString::new(py, "streams").into_any()));
    }
    // До смены выбранного варианта его карточка не продолжает ответ.
    if !db
        .run(
            "UPDATE messages SET status = 'streaming', error = NULL WHERE id = ? AND chat_id = ? \
                AND status = 'done' AND unchosen = 0",
            (&mid, chat),
        )?
        .getattr("rowcount")?
        .eq(1)?
    {
        return Ok(None);
    }
    let message = db.one(
        "SELECT content, reasoning, reasoning_sec, usage, gen_ms, total_ms FROM messages \
                        WHERE id = ?",
        (&mid,),
    )?;
    let user = db.one(
        "SELECT id FROM messages WHERE chat_id = ? AND role = 'user' \
                     ORDER BY created DESC, rowid DESC LIMIT 1",
        (chat,),
    )?;
    let id = if user.is_none() {
        None
    } else {
        Some(user.get_item("id")?)
    };
    db.run("INSERT INTO chat_turn_requests(chat_id,request_id,fingerprint,user_message_id,assistant_message_id) \
            VALUES (?, ?, ?, ?, ?)",(chat,body.getattr("request_id")?,pending_signature(&pid,body)?,id.clone().unwrap_or_else(||PyString::new(py,"").into_any()),&mid))?;
    Ok(Some((mid, message, id).into_pyobject(py)?.into_any()))
}

#[pyfunction]
pub(crate) fn pending_reminders<'py>(
    sent: &Dict<'py>,
    rows: &Obj<'py>,
    timing: (f64, f64, usize),
    push: &Obj<'py>,
) -> PyResult<()> {
    pending_prune(sent, rows)?;
    let screen = push.call_method0("on_screen")?;
    for row in rows.try_iter()? {
        let row = row?;
        let uid = row.get_item("user_id")?;
        let intervals = push.call_method1("reminders", (&uid,))?;
        let muted = push.call_method1("muted", (&uid, "ask"))?;
        if let Some((path, tag, skip)) = pending_targets(
            sent,
            &row,
            intervals.cast::<PyDict>()?,
            &muted,
            &screen,
            timing,
        )? {
            let options = obj!(sent.py(),"title"=>push.getattr("STUDIO")?,"quiet"=>true,"kind"=>"ask","skip"=>skip);
            push.call_method(
                "notify_later",
                (uid, push.getattr("DECISION_NOTICE")?, path, tag),
                Some(&options),
            )?;
        }
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pending_save, m)?)?;
    m.add_function(wrap_pyfunction!(pending_unanswer, m)?)?;
    m.add_function(wrap_pyfunction!(pending_supersede, m)?)?;
    m.add_function(wrap_pyfunction!(pending_reopen, m)?)?;
    m.add_function(wrap_pyfunction!(pending_reminders, m)?)?;
    Ok(())
}
