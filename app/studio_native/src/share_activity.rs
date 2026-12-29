//! Разрешённые источники ссылок, смена снимка и повторные уведомления карточек.
use crate::response::{paused_view, reminder_plan};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

#[pyfunction]
fn share_live_filter<'py>(
    feeds: &Dict<'py>,
    record_sql: &Value<'py>,
) -> PyResult<(Dict<'py>, String)> {
    let rules = PyDict::new(feeds.py());
    let mut clauses = Vec::new();
    let mut add = |name: &str, rule: String| -> PyResult<()> {
        clauses.push(format!("(s.item_kind = '{name}' AND {rule})"));
        rules.set_item(name, rule)
    };
    for table in ["transcripts", "scans", "translations", "speeches"] {
        let policy = record_sql.call1((table,))?;
        add(
            table,
            format!(
                "s.item_id IN (SELECT id FROM {table} WHERE deleted IS NULL \
                             AND user_id = s.user_id AND NOT {policy})"
            ),
        )?;
    }
    for (table, feed) in feeds {
        let name = table.extract::<&str>()?;
        if !matches!(name, "images" | "videos") {
            return Err(PyValueError::new_err("gallery"));
        }
        add(
            name,
            format!(
                "(s.item_id IN (SELECT id FROM {name} WHERE deleted IS NULL \
            AND user_id = s.user_id) OR EXISTS (SELECT 1 FROM ({feed}) v WHERE v.user_id = s.user_id AND v.media_id = s.item_id \
            AND EXISTS (SELECT 1 FROM mcp_servers p WHERE p.id = v.server_id AND p.protected = 0)))"
            ),
        )?;
    }
    let speech = record_sql.call1(("speeches",))?;
    add(
        "speech_chats",
        format!(
            "s.item_id IN (SELECT chat_id FROM speeches WHERE deleted IS NULL \
        AND user_id = s.user_id) AND NOT EXISTS (SELECT 1 FROM speeches WHERE chat_id = s.item_id AND user_id = s.user_id \
        AND {speech})"
        ),
    )?;
    add(
        "owui",
        "CAST(substr(s.item_id, 1, instr(s.item_id, ':') - 1) AS INTEGER) IN \
        (SELECT id FROM owui_accounts WHERE user_id = s.user_id)"
            .to_owned(),
    )?;
    Ok((
        rules,
        format!(
            " AND (s.chat_id IS NULL OR s.chat_id IN (SELECT id FROM chats WHERE deleted IS NULL \
        AND protected_used = 0)) AND (s.item_kind IS NULL OR {})",
            clauses.join(" OR ")
        ),
    ))
}

type Snapshot<'py> = (Value<'py>, Value<'py>, Value<'py>);
type NewLink<'py> = (Value<'py>, Value<'py>, Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(crate) fn share_writes<'py>(
    uid: &Value<'py>,
    sid: &Value<'py>,
    source: &Dict<'py>,
    current: &Value<'py>,
    sealed: Snapshot<'py>,
    new: Option<NewLink<'py>>,
    files: &Value<'py>,
) -> PyResult<(Value<'py>, List<'py>, List<'py>)> {
    let py = uid.py();
    let (snapshot, placeholder, label) = sealed;
    let queries = PyList::empty(py);
    let id = if let Some((digest, encrypted, pin, now, days)) = new {
        if current.is_truthy()? {
            queries.append((
                "DELETE FROM chat_shares WHERE id = ?",
                (current.get_item("id")?,),
            ))?;
        }
        let args = PyList::new(py, [sid, uid])?;
        for key in ["chat_id", "agent_id", "project", "session_id", "engine"] {
            args.append(source.get_item(key)?)?;
        }
        for item in [digest, encrypted, pin, placeholder, snapshot, now.clone()] {
            args.append(item)?;
        }
        args.append(if days.is_none() {
            None
        } else {
            Some(now.add(days.mul(86400)?)?)
        })?;
        args.append(label)?;
        args.append(source.get_item("item_kind")?)?;
        args.append(source.get_item("item_id")?)?;
        queries.append(("INSERT INTO chat_shares(id,user_id,chat_id,agent_id,project,session_id,engine,token_hash,token_enc,\
                        pin_hash,snapshot,sealed,created,expires,label,item_kind,item_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",args))?;
        sid.clone()
    } else {
        let id = current.get_item("id")?;
        queries.append((
            "UPDATE chat_shares SET sealed = ?, snapshot = ?, label = ? WHERE id = ?",
            (snapshot, placeholder, label, &id),
        ))?;
        queries.append(("DELETE FROM chat_share_files WHERE share_id = ?", (&id,)))?;
        id
    };
    let bindings = PyList::empty(py);
    let seen = PySet::empty(py)?;
    for mid in files.try_iter()? {
        let mid = mid?;
        if !seen.contains(&mid)? {
            seen.add(&mid)?;
            bindings.append((&id, mid))?;
        }
    }
    Ok((id, queries, bindings))
}

#[pyfunction]
pub(crate) fn share_view_writes<'py>(
    sid: &Value<'py>,
    digest: &Value<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<List<'py>> {
    let queries = PyList::empty(sid.py());
    queries.append((
        "DELETE FROM chat_share_visitors WHERE digest IN (SELECT digest FROM chat_share_visitors \
        WHERE share_id = ? ORDER BY expires DESC LIMIT -1 OFFSET 99)",
        (sid,),
    ))?;
    queries.append((
        "INSERT INTO chat_share_visitors(digest,share_id,expires) VALUES(?,?,?)",
        (digest, sid, now + lifetime),
    ))?;
    Ok(queries)
}

#[pyfunction]
pub(crate) fn share_visitor_query<'py>(
    live: &str,
    digest: &Value<'py>,
    now: &Value<'py>,
    expired: bool,
) -> PyResult<Query<'py>> {
    let args = PyList::new(digest.py(), [digest.clone(), now.call0()?])?;
    let (fields, condition) = if expired {
        ("1", "")
    } else {
        args.append(now.call0()?)?;
        ("s.id, s.user_id", " AND v.expires > ?")
    };
    Ok((
        format!(
            "SELECT {fields} FROM chat_share_visitors v JOIN chat_shares s ON s.id = v.share_id \
        JOIN users u ON u.id = s.user_id WHERE v.digest = ?{condition} AND u.disabled = 0 \
        AND (s.expires IS NULL OR s.expires > ?){live}"
        ),
        args,
    ))
}

#[pyfunction]
pub(super) fn pending_status(
    pending: &Value<'_>,
    action: &Value<'_>,
    actions: &Dict<'_>,
    now: &Value<'_>,
    ttl: f64,
) -> PyResult<&'static str> {
    if pending.is_none() {
        return Ok("gone");
    }
    let Some(choices) = actions.get_item(pending.get_item("kind")?)? else {
        return Ok("gone");
    };
    if !choices.contains(action)? {
        return Ok("invalid");
    }
    if !pending.get_item("resolved")?.is_none() {
        return Ok("gone");
    }
    Ok(
        if now.call0()?.extract::<f64>()? - pending.get_item("created")?.extract::<f64>()? > ttl {
            "expired"
        } else {
            "open"
        },
    )
}

#[pyfunction]
pub(crate) fn pending_cards<'py>(
    rows: &Value<'py>,
    now: &Value<'py>,
    ttl: f64,
    expire: &Value<'py>,
    payload: &Value<'py>,
    fields: Vec<String>,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if now.call0()?.extract::<f64>()? - row.get_item("created")?.extract::<f64>()? > ttl {
            expire.call1((row,))?;
            continue;
        }
        let view = payload.call1((&row, "view"))?;
        if !view.is_none() {
            out.set_item(
                row.get_item("message_id")?,
                paused_view(&row, view.cast()?, fields.clone())?,
            )?;
        }
    }
    Ok(out)
}

type SinceQuery = (&'static str, (f64,));
#[pyfunction]
pub(crate) fn pending_queries(now: f64, ttl: f64) -> (SinceQuery, SinceQuery) {
    (
        (
            "SELECT id,message_id FROM chat_pending WHERE resolved IS NULL AND created<?",
            (now - ttl,),
        ),
        (
            "SELECT p.id, p.chat_id, p.created, c.user_id, c.seen FROM chat_pending p JOIN chats c ON c.id = p.chat_id \
     JOIN messages m ON m.id = p.message_id AND m.unchosen = 0 JOIN users u ON u.id = c.user_id \
     WHERE p.resolved IS NULL AND p.created >= ? AND c.deleted IS NULL AND u.disabled = 0",
            (now - ttl,),
        ),
    )
}

#[pyfunction]
pub(crate) fn pending_prune(sent: &Dict<'_>, rows: &Value<'_>) -> PyResult<()> {
    let active = PySet::empty(sent.py())?;
    for row in rows.try_iter()? {
        active.add(row?.get_item("id")?)?;
    }
    for pid in sent.keys() {
        if !active.contains(&pid)? {
            sent.del_item(pid)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn pending_targets<'py>(
    sent: &Dict<'py>,
    row: &Value<'py>,
    intervals: &Dict<'py>,
    muted: &Value<'py>,
    screen: &Value<'py>,
    timing: (f64, f64, usize),
) -> PyResult<Option<(String, String, Value<'py>)>> {
    let (now, started, maximum) = timing;
    let created = row.get_item("created")?.extract::<f64>()?.max(started);
    let seen = row
        .get_item("seen")?
        .extract::<Option<f64>>()?
        .unwrap_or_default();
    let pid = row.get_item("id")?;
    let records = sent
        .get_item(&pid)?
        .map(|v| v.cast_into::<PyDict>())
        .transpose()?
        .unwrap_or_else(|| PyDict::new(row.py()));
    let (due, updates) = reminder_plan(
        intervals,
        muted,
        screen,
        &records,
        (now, created, seen),
        maximum,
    )?;
    if !updates.is_empty() {
        records.update(updates.as_mapping())?;
        sent.set_item(pid, records)?;
    }
    if due.is_empty() {
        return Ok(None);
    }
    let chat = row.get_item("chat_id")?;
    let skip = PyFrozenSet::new(row.py(), intervals.keys().iter())?
        .as_any()
        .sub(&due)?;
    Ok(Some((
        format!("chat/{chat}"),
        format!("chat-ask-{chat}"),
        skip,
    )))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(share_live_filter, m)?)?;
    m.add_function(wrap_pyfunction!(share_writes, m)?)?;
    m.add_function(wrap_pyfunction!(share_view_writes, m)?)?;
    m.add_function(wrap_pyfunction!(share_visitor_query, m)?)?;
    m.add_function(wrap_pyfunction!(pending_status, m)?)?;
    m.add_function(wrap_pyfunction!(pending_cards, m)?)?;
    m.add_function(wrap_pyfunction!(pending_queries, m)?)?;
    m.add_function(wrap_pyfunction!(pending_prune, m)?)?;
    m.add_function(wrap_pyfunction!(pending_targets, m)?)?;
    Ok(())
}
