//! Порядок вложений, записи хода и отбор диалогов при смене подключения.
use crate::agent_json::{default_json, json_bytes};
use crate::digests::sha256_hex;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

/// PNG, JPEG или WebP по первым байтам: `.jfif`, фото без расширения или с чужим (не документа).
#[pyfunction]
fn chat_photo_header(data: &[u8]) -> bool {
    data.starts_with(b"\x89PNG\r\n\x1a\n")
        || data.starts_with(b"\xff\xd8\xff")
        || (data.starts_with(b"RIFF") && data.get(8..12) == Some(b"WEBP"))
}

#[pyfunction]
pub(crate) fn draft_query<'py>(
    uid: &Value<'py>,
    ids: &Value<'py>,
    estimate: bool,
) -> PyResult<Option<Query<'py>>> {
    let py = uid.py();
    let seen = PySet::empty(py)?;
    let args = PyList::empty(py);
    for id in ids.try_iter()? {
        let id = id?;
        if !seen.contains(&id)? {
            args.append(seen.len())?;
            args.append(&id)?;
            seen.add(id)?;
        }
    }
    if seen.is_empty() {
        return Ok(None);
    }
    args.append(uid)?;
    // В оценке нет нераспознанных и недоступных файлов. При записи хода пропуск — ошибка,
    // поэтому LEFT JOIN сохраняет позицию каждого запрошенного вложения.
    let marks = vec!["(?,?)"; seen.len()].join(",");
    let (join, condition) = if estimate {
        ("JOIN", " WHERE a.kind != 'document' OR a.text IS NOT NULL")
    } else {
        ("LEFT JOIN", "")
    };
    let sql = format!(
        "WITH chosen(pos, aid) AS (VALUES {marks}) SELECT a.* FROM chosen {join} attachments a \
                     ON a.id = chosen.aid AND a.user_id = ? AND a.message_id IS NULL{condition} ORDER BY chosen.pos"
    );
    Ok(Some((sql, args)))
}

#[pyfunction]
pub(crate) fn cleaner_documents<'py>(rows: &List<'py>) -> PyResult<Option<List<'py>>> {
    let docs = PyList::empty(rows.py());
    for row in rows {
        if row.get_item("kind")?.eq("document")? {
            if row.get_item("text")?.is_none() {
                return Ok(None);
            }
            docs.append(row)?;
        }
    }
    Ok(Some(docs))
}

#[pyfunction]
pub(crate) fn dialog_last_query<'py>(chat: &Value<'py>, user: bool) -> PyResult<Query<'py>> {
    let condition = if user { " AND role = 'user'" } else { "" };
    Ok((
        format!(
            "SELECT id FROM messages WHERE chat_id = ? AND unchosen = 0{condition} ORDER BY created DESC, rowid DESC LIMIT 1"
        ),
        PyList::new(chat.py(), [chat])?,
    ))
}

#[pyfunction]
pub(crate) fn dialog_history_query<'py>(chat: &Value<'py>, variants: bool) -> PyResult<Query<'py>> {
    let condition = if variants { "" } else { " AND unchosen = 0" };
    Ok((
        format!("SELECT * FROM messages WHERE chat_id = ?{condition} ORDER BY created, rowid"),
        PyList::new(chat.py(), [chat])?,
    ))
}

#[pyfunction]
pub(crate) fn dialog_skill_query<'py>(
    chat: &Value<'py>,
    target: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(chat.py(), [chat])?;
    let mut sql = String::from(
        "SELECT id, content, skill FROM messages WHERE chat_id = ? AND unchosen = 0 AND skill IS NOT NULL",
    );
    if !target.is_none() {
        args.append(target.get_item("created")?)?;
        args.append(target.get_item("rowid")?)?;
        sql.push_str(" AND (created, rowid) <= (?, ?)");
    }
    sql.push_str(" ORDER BY created DESC, rowid DESC LIMIT 1");
    Ok((sql, args))
}

#[pyfunction]
pub(crate) fn dialog_variant_writes<'py>(
    chat: &Value<'py>,
    user: &Value<'py>,
) -> PyResult<List<'py>> {
    let args = (chat, user.get_item("created")?, user.get_item("rowid")?);
    PyList::new(
        chat.py(),
        [
            (
                "DELETE FROM messages WHERE chat_id = ? AND role = 'assistant' AND content = '' AND (created, rowid) > (?, ?)",
                args.clone(),
            ),
            (
                "UPDATE messages SET unchosen = 1 WHERE chat_id = ? AND role = 'assistant' AND (created, rowid) > (?, ?)",
                args,
            ),
        ],
    )
}

#[pyfunction]
pub(crate) fn dialog_delete_query<'py>(
    chat: &Value<'py>,
    start: &Value<'py>,
    following: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(
        chat.py(),
        [chat.clone(), start.get_item(0)?, start.get_item(1)?],
    )?;
    let mut sql =
        String::from("DELETE FROM messages WHERE chat_id = ? AND (created, rowid) >= (?, ?)");
    if !following.is_none() {
        args.append(following.get_item(0)?)?;
        args.append(following.get_item(1)?)?;
        sql.push_str(" AND (created, rowid) < (?, ?)");
    }
    Ok((sql, args))
}

type Pair<'py> = (Value<'py>, Value<'py>);

#[pyfunction]
pub(crate) fn dialog_user_writes<'py>(
    chat: &Value<'py>,
    mid: &Value<'py>,
    content: &Value<'py>,
    mark: &Value<'py>,
    route: Pair<'py>,
    now: &Value<'py>,
    edit: Option<Pair<'py>>,
) -> PyResult<List<'py>> {
    let queries = PyList::empty(chat.py());
    let (via, model) = route;
    if let Some((target, removed)) = edit {
        queries.append((
            "DELETE FROM messages WHERE chat_id = ? AND (created, rowid) > (?, ?)",
            (chat, target.get_item("created")?, target.get_item("rowid")?),
        ))?;
        for aid in removed.try_iter()? {
            queries.append((
                "DELETE FROM attachments WHERE message_id = ? AND id = ?",
                (mid, aid?),
            ))?;
        }
        queries.append((
            "UPDATE messages SET content = ?, skill = ?, via = ?, model = ? WHERE id = ?",
            (content, mark, via, model, mid),
        ))?;
    } else {
        queries.append((
            "DELETE FROM messages WHERE chat_id = ? AND unchosen = 1",
            (chat,),
        ))?;
        queries.append((
            "INSERT INTO messages(id, chat_id, role, content, skill, status, via, model, created) \
                         VALUES (?, ?, 'user', ?, ?, 'done', ?, ?, ?)",
            (mid, chat, content, mark, via, model, now),
        ))?;
    }
    Ok(queries)
}

#[pyfunction]
pub(crate) fn dialog_answer_writes<'py>(
    chat: &Value<'py>,
    message_ids: Pair<'py>,
    route: Pair<'py>,
    now: &Value<'py>,
    consent: &Value<'py>,
    update: Pair<'py>,
    receipt: Option<Pair<'py>>,
) -> PyResult<List<'py>> {
    let queries = PyList::empty(chat.py());
    let (user, answer) = message_ids;
    let (via, model) = route;
    let (title, protected) = update;
    queries.append(("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at, \
                     transcript_consent) VALUES (?, ?, 'assistant', '', 'streaming', ?, ?, ?, ?, ?)",
                    (&answer,chat,via,model,now,now,consent)))?;
    queries.append((
        "UPDATE chats SET title = ?, updated = ?, protected_used = max(protected_used, ?), \
                     web = CASE WHEN protected_used OR ? THEN 0 ELSE web END WHERE id = ?",
        (title, now, &protected, &protected, chat),
    ))?;
    if let Some((id, fingerprint)) = receipt {
        queries.append(("INSERT INTO chat_turn_requests(chat_id,request_id,fingerprint,user_message_id,assistant_message_id) \
                        VALUES (?, ?, ?, ?, ?)",(chat,id,fingerprint,user,answer)))?;
    }
    Ok(queries)
}

type Consent<'py> = (
    String,
    (
        &'static str,
        (Value<'py>, Value<'py>, String, Value<'py>, Value<'py>),
    ),
);

#[pyfunction]
pub(crate) fn dialog_consent_query<'py>(
    chat: &Value<'py>,
    endpoint: &Value<'py>,
    model: &Value<'py>,
    last: &Value<'py>,
) -> PyResult<Consent<'py>> {
    let recipient = sha256_hex(json_bytes(endpoint, true, false, None, true)?.as_any())?;
    Ok((
        recipient.clone(),
        (
            "SELECT 1 FROM messages WHERE chat_id = ? AND role = 'assistant' AND model = ? AND transcript_consent = ? \
                        AND (created, rowid) > (?, ?) LIMIT 1",
            (
                chat.clone(),
                model.clone(),
                recipient,
                last.get_item(0)?,
                last.get_item(1)?,
            ),
        ),
    ))
}

fn optional_json<'py>(value: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if value.is_truthy()? {
        Ok(Some(default_json(value)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(crate) fn dialog_finish_query<'py>(
    mid: &Value<'py>,
    content: &Value<'py>,
    status: &Value<'py>,
    thought: Pair<'py>,
    error: &Value<'py>,
    metrics: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
) -> PyResult<Value<'py>> {
    let (usage, generated, total, params) = metrics;
    let args = (
        content,
        status,
        thought.0,
        thought.1,
        error,
        optional_json(&usage)?,
        generated,
        total,
        optional_json(&params)?,
        mid,
    );
    Ok(("UPDATE messages SET content = ?, status = ?, reasoning = ?, reasoning_sec = ?, error = ?, \
        usage = ?, gen_ms = ?, total_ms = ?, applied_parameters = ? WHERE id = ? AND status = 'streaming'",
        args).into_pyobject(mid.py())?.into_any())
}

#[pyfunction]
pub(crate) fn dialog_patch_query<'py>(
    chat: &Value<'py>,
    fields: &Dict<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::empty(chat.py());
    let mut assignments = Vec::new();
    for (field, val) in fields {
        let key = field.extract::<&str>()?;
        match key {
            "title" | "pinned" | "connection_id" | "model" | "mcp_model_sid" | "mcp_ids"
            | "mcp_off" | "mcp_tools_off" | "web_consent" | "thinking" | "effort" | "sampling"
            | "web" | "role_id" | "project_id" => (),
            _ => return Err(PyValueError::new_err("dialog field")),
        }
        assignments.push(format!("{key} = ?"));
        args.append(val)?;
    }
    args.append(chat)?;
    Ok((
        format!("UPDATE chats SET {} WHERE id = ?", assignments.join(", ")),
        args,
    ))
}

#[pyfunction]
pub(crate) fn dialog_move_query<'py>(
    uid: &Value<'py>,
    conn: &Value<'py>,
    model: &Value<'py>,
    rows: &List<'py>,
    trusted: bool,
    present: &Value<'py>,
) -> PyResult<(Dict<'py>, Option<Query<'py>>)> {
    let py = uid.py();
    let mcp = conn.getattr("proxied")?.is_truthy()? && !conn.getattr("cleaner")?.is_truthy()?;
    let args = PyList::new(py, [conn.getattr("id")?, model.clone(), uid.clone()])?;
    for row in rows {
        if (trusted || !row.get_item("protected_used")?.is_truthy()?)
            && (mcp
                || !present
                    .call1((uid, row.get_item("mcp_ids")?))?
                    .is_truthy()?)
        {
            args.append(row.get_item("id")?)?;
        }
    }
    let count = args.len() - 3;
    let query=(count>0).then(||{
        let marks=vec!["?";count].join(",");
        (format!("UPDATE chats SET connection_id = ?, model = ? WHERE user_id = ? AND id IN ({marks})"),args)
    });
    Ok((obj!(py,"moved"=>count,"kept"=>rows.len()-count), query))
}

#[pyfunction]
pub(super) fn dialog_streams<'py>(
    streams: &Dict<'py>,
    chat: &Value<'py>,
    uid: &Value<'py>,
    message: &Value<'py>,
    waiting: bool,
) -> PyResult<List<'py>> {
    let selected = PyList::empty(streams.py());
    for (_, st) in streams {
        if (!chat.is_none() && !st.getattr("chat_id")?.eq(chat)?)
            || (!uid.is_none() && !st.getattr("user_id")?.eq(uid)?)
            || (!message.is_none() && !st.getattr("message_id")?.eq(message)?)
        {
            continue;
        }
        if waiting {
            if st.getattr("card_wait")?.is_none() {
                continue;
            }
            st.setattr("gave_up", true)?;
        }
        selected.append(st)?;
    }
    Ok(selected)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_photo_header, m)?)?;
    m.add_function(wrap_pyfunction!(draft_query, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_documents, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_last_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_history_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_skill_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_variant_writes, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_delete_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_user_writes, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_answer_writes, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_consent_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_finish_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_patch_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_move_query, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_streams, m)?)?;
    Ok(())
}
