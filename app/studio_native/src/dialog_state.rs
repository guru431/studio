//! Снимок свойств диалога, проверка незавершённых ответов и выбор границы пересказа.
use crate::assistant_tools::saved_summary;
use crate::dialog_delivery::chat_answer_busy;
use crate::dialog_inputs::dialog_last_skill;
use crate::dialog_turns::{chat_summary_head, chat_tool_rounds};
use crate::sqlite::{Db, Obj};
use crate::turn_material::active_summary_id;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Head<'py> = (Obj<'py>, Obj<'py>, usize, Option<(Obj<'py>, Obj<'py>)>);

#[pyfunction]
pub(super) fn dialog_current<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid),
    )
}

#[pyfunction]
pub(crate) fn dialog_summary_prefix<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    rows: &Bound<'py, PyList>,
    upto: &Obj<'py>,
    template: &Obj<'py>,
) -> PyResult<Option<Head<'py>>> {
    let py = db.py();
    let row = db.one(
        "SELECT summary, summary_upto FROM chats WHERE id = ?",
        (chat,),
    )?;
    let Some((text, index)) = saved_summary(&row, rows)? else {
        return Ok(None);
    };
    let saved = (&text, index).into_bound_py_any(py)?;
    let Some(boundary) = active_summary_id(&saved, rows, upto)? else {
        return Ok(None);
    };
    let skill = dialog_last_skill(db, chat, &boundary)?;
    let empty = py.None().into_bound(py);
    let prefix = chat_summary_head(
        &text,
        skill.as_ref().map_or(&empty, |pair| &pair.1),
        template,
    )?;
    Ok(Some((prefix, text, index, skill)))
}

#[pyfunction]
pub(super) fn dialog_ratio<'py>(
    db: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    default: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !conn.is_none() {
        let row = db.one(
            "SELECT ratio FROM model_facts WHERE connection_id = ? AND model = ?",
            (conn.getattr("id")?, model),
        )?;
        if !row.is_none() {
            let ratio = row.get_item(0)?;
            if !ratio.is_none() {
                return Ok(ratio);
            }
        }
    }
    Ok(default.clone())
}

#[pyfunction]
pub(super) fn dialog_busy(
    db: &Obj<'_>,
    chat: &Obj<'_>,
    compact: &Obj<'_>,
    streams: &Obj<'_>,
    now: &Obj<'_>,
    ttl: f64,
) -> PyResult<Option<&'static str>> {
    if compact.contains(chat)? {
        return Ok(Some("compacting"));
    }
    if streams.call1((chat,))?.is_truthy()? {
        return Ok(Some("server"));
    }
    let rows = db.run(
        "SELECT via, status, alive_at FROM messages WHERE chat_id = ? AND status = 'streaming'",
        (chat,),
    )?;
    chat_answer_busy(&rows, now, ttl)
}

#[pyfunction]
pub(super) fn dialog_round_limit(
    db: &Obj<'_>,
    key: &Obj<'_>,
    default: i64,
    minimum: i64,
    maximum: i64,
) -> PyResult<i64> {
    let row = db.one("SELECT value FROM settings WHERE key = ?", (key,))?;
    chat_tool_rounds(&row, default, minimum, maximum)
}

#[pyfunction]
pub(super) fn dialog_active_ids<'py>(db: &Obj<'py>, uid: i64) -> PyResult<Bound<'py, PySet>> {
    let out = PySet::empty(db.py())?;
    for row in db
        .run(
            "SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL",
            (uid,),
        )?
        .try_iter()?
    {
        out.add(row?.get_item("id")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn dialog_create<'py>(
    db: &Obj<'py>,
    uid: i64,
    chat: &Obj<'py>,
    project: &Obj<'py>,
    pair: (Obj<'py>, Obj<'py>),
    body: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    let py = db.py();
    let sampling = body.getattr("sampling")?;
    let params = if sampling.is_truthy()? {
        sampling.call_method("model_dump_json", (), Some(&obj!(py,"exclude_none"=>true)))?
    } else {
        py.None().into_bound(py)
    };
    let thinking = !body.getattr("thinking")?.is(false.into_pyobject(py)?);
    db.run("INSERT INTO chats(id, user_id, title, connection_id, model, created, updated, mcp_model_sid, seen, \
        project_id, sampling, thinking) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (chat,uid,pair.0,pair.1,now,now,body.getattr("mcp_model_sid")?,now,project,params,thinking))?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_last_user<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id, created, rowid, content FROM messages WHERE chat_id = ? AND role = 'user' ORDER \
        BY created DESC, rowid DESC LIMIT 1",
        (chat,),
    )
}

#[pyfunction]
pub(super) fn dialog_set_round_limit<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    value: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = \
        excluded.value",
        (key, value),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_return_to_inbox<'py>(
    db: &Obj<'py>,
    inbox: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chats SET project_id=? WHERE id=? AND user_id=?",
        (inbox, chat, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_remove_empty<'py>(db: &Obj<'py>, chat: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM chats WHERE id = ? AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ?)",
        (chat, chat),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_mark_deleted<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chats SET deleted = ? WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (now, chat, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_owned<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM chats WHERE id = ? AND user_id = ?",
        (chat, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_token_budget<'py>(
    db: &Obj<'py>,
    tokens: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE users SET chat_token_budget = ? WHERE id = ?",
        (tokens, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_seen<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chats SET seen = ? WHERE id = ? AND user_id = ?",
        (now, chat, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_timezone<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT timezone FROM users WHERE id = ?", (uid,))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_current, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_prefix, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_ratio, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_busy, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_round_limit, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_active_ids, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_create, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_last_user, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_set_round_limit, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_return_to_inbox, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_remove_empty, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_mark_deleted, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_owned, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_token_budget, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_seen, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_timezone, m)?)?;
    Ok(())
}
