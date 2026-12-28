//! Действия рабочего места, записи сессий помощников и завершение Studio CLI.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::default_json;
use crate::project_state::{workspace_pin_data, workspace_tabs};
use crate::sessions::agent_chats;
use pyo3::types::PyString;
type Query<'py> = (&'static str, Tuple<'py>);

fn tab_table(member: bool) -> &'static str {
    if member {
        "code_member_tabs"
    } else {
        "code_tabs"
    }
}

#[pyfunction]
pub(super) fn workspace_read<'py>(
    uid: i64,
    body: &Value<'py>,
    member: bool,
) -> PyResult<Option<(String, Tuple<'py>)>> {
    let py = body.py();
    Ok(match body.getattr("op")?.extract::<&str>()? {
        "pin" => Some((
            "SELECT pinned_projects FROM code_place WHERE user_id = ?".into(),
            (uid,).into_pyobject(py)?,
        )),
        "open" | "close" | "move" => Some((
            format!(
                "SELECT tabs, active FROM {} WHERE user_id = ? AND agent_id = ? AND project = ?",
                tab_table(member)
            ),
            (uid, body.getattr("aid")?, body.getattr("pid")?).into_pyobject(py)?,
        )),
        _ => None,
    })
}

#[pyfunction]
pub(super) fn workspace_writes<'py>(
    uid: i64,
    body: &Value<'py>,
    member: bool,
    row: &Value<'py>,
    now: &Value<'py>,
    tabs: usize,
    projects: usize,
) -> PyResult<(List<'py>, Option<Query<'py>>)> {
    let py = body.py();
    let aid = body.getattr("aid")?.extract::<i64>()?;
    let pid = body.getattr("pid")?;
    let action = body.getattr("op")?;
    let op = action.extract::<&str>()?;
    let table = tab_table(member);
    let writes = PyList::empty(py);
    if matches!(op, "open" | "close" | "move") {
        let scope = (uid, aid, &pid).into_pyobject(py)?;
        let index = match op {
            "open" => tabs,
            "move" => body.getattr("index")?.extract()?,
            _ => 0,
        };
        if let Some(change) = workspace_tabs(
            table,
            &scope,
            row,
            op,
            body.getattr("chat")?.extract()?,
            index,
            now,
        )? {
            writes.append(change)?;
        }
    }
    let prune = if op == "open" {
        Some((
            "SELECT 0 AS member, rowid AS pos, touched FROM code_tabs WHERE user_id = ? \
            UNION ALL SELECT 1, rowid, touched FROM code_member_tabs WHERE user_id = ? \
            ORDER BY touched DESC, pos DESC LIMIT -1 OFFSET ?",
            (uid, uid, projects).into_pyobject(py)?,
        ))
    } else {
        None
    };
    match op {
        "open" | "place" => {
            let view = if op == "open" {
                PyString::new(py, "chat").into_any()
            } else {
                body.getattr("view")?
            };
            writes.append(("INSERT INTO code_place(user_id, agent_id, project, view) VALUES (?, ?, ?, ?) \
                ON CONFLICT(user_id) DO UPDATE SET agent_id = excluded.agent_id, project = excluded.project, \
                view = excluded.view",(uid,aid,&pid,view)))?;
            writes.append((format!("UPDATE {table} SET touched = ? WHERE user_id = ? AND agent_id = ? AND project = ?"),(now,uid,aid,pid)))?;
        }
        "pin" => {
            let pins = workspace_pin_data(
                row,
                aid,
                pid.extract()?,
                body.getattr("pinned")?.extract()?,
                projects,
            )?;
            writes.append((
                "INSERT INTO code_place(user_id, pinned_projects) VALUES (?, ?) \
                ON CONFLICT(user_id) DO UPDATE SET pinned_projects = excluded.pinned_projects",
                (uid, pins),
            ))?;
        }
        "panel" => writes.append((
            "INSERT INTO code_place(user_id, panel_id) VALUES (?, ?) \
                ON CONFLICT(user_id) DO UPDATE SET panel_id = excluded.panel_id",
            (uid, aid),
        ))?,
        _ => {}
    }
    Ok((writes, prune))
}

#[pyfunction]
pub(super) fn workspace_drop<'py>(
    aid: i64,
    pid: &str,
    chat: &str,
    rows: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let changes = PyList::empty(py);
    let none = py.None().into_bound(py);
    for row in rows.try_iter()? {
        let row = row?;
        let table = tab_table(row.get_item("member")?.is_truthy()?);
        let scope = (row.get_item("user_id")?, aid, pid).into_pyobject(py)?;
        if let Some(change) = workspace_tabs(table, &scope, &row, "close", chat, 0, &none)? {
            changes.append(change)?;
        }
    }
    Ok(changes)
}

#[pyfunction]
pub(super) fn agent_chat_listing<'py>(
    data: &Value<'py>,
    rows: &Value<'py>,
    scope: (i64, String),
    studio: bool,
    access: &Value<'py>,
) -> PyResult<(Dict<'py>, Option<Query<'py>>)> {
    let py = data.py();
    let marks = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        marks.set_item(row.get_item("session_id")?, row)?;
    }
    let (aid, pid) = scope;
    let (result, drafts) = agent_chats(data, &marks, &pid, studio, access)?;
    let query = if drafts.is_empty() {
        None
    } else {
        Some((
            "UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ? \
            AND session_id IN (SELECT value FROM json_each(?))",
            (aid, pid, default_json(&drafts)?).into_pyobject(py)?,
        ))
    };
    Ok((result, query))
}

#[pyfunction]
pub(super) fn agent_chat_insert<'py>(
    uid: i64,
    aid: i64,
    pid: &str,
    cid: &Value<'py>,
    now: &Value<'py>,
    engine: &str,
    draft: bool,
) -> PyResult<Query<'py>> {
    Ok((
        "INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine, \
        origin, new_draft) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, 'studio', ?)",
        (uid, aid, pid, cid, now, now, engine, u8::from(draft)).into_pyobject(cid.py())?,
    ))
}

#[pyfunction]
pub(super) fn agent_chat_state<'py>(
    scope: (i64, i64, String, String),
    state: &str,
    engine: &str,
    now: &Value<'py>,
    create: bool,
) -> PyResult<Query<'py>> {
    let (uid, aid, pid, cid) = scope;
    if create {
        Ok((
            "INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine) \
            VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(agent_id, session_id) \
            DO UPDATE SET state=excluded.state, updated=excluded.updated WHERE project=excluded.project",
            (uid, aid, pid, cid, state, now, now, engine).into_pyobject(now.py())?,
        ))
    } else {
        Ok((
            "UPDATE code_chats SET state = ?, updated = ? WHERE user_id = ? AND agent_id = ? \
            AND session_id = ? AND project = ?",
            (state, now, uid, aid, cid, pid).into_pyobject(now.py())?,
        ))
    }
}

#[pyfunction]
pub(super) fn cli_turn_open<'py>(
    uid: i64,
    aid: i64,
    args: &Dict<'py>,
    turn: &str,
    now: f64,
) -> PyResult<List<'py>> {
    args.set_item("studio_turn", turn)?;
    let writes = PyList::empty(args.py());
    writes.append((
        "DELETE FROM studio_cli_turns WHERE created<?",
        (now - 86400.0,),
    ))?;
    writes.append(("INSERT INTO studio_cli_turns(agent_id,turn,user_id,project,chat,created) VALUES(?,?,?,?,?,?)",
        (aid,turn,uid,args.as_any().get_item("project")?,args.as_any().get_item("chat")?,now)))?;
    Ok(writes)
}

#[pyfunction]
pub(super) fn cli_turn_end<'py>(
    aid: i64,
    turn: &Value<'py>,
    completed: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<List<'py>> {
    let writes = PyList::empty(turn.py());
    if !turn.is_instance_of::<PyString>() || turn.len()? != 32 {
        return Ok(writes);
    }
    if completed.is_truthy()? {
        let stamp = now.call0()?;
        let project = completed.get_item(0)?;
        let chat = completed.get_item(1)?;
        writes.append(("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,engine) \
        SELECT a.user_id,t.agent_id,t.project,t.chat,'open',?,?,'studio' FROM studio_cli_turns t \
        JOIN agents a ON a.id=t.agent_id WHERE t.agent_id=? AND t.turn=? AND t.project=? AND t.chat=? \
        ON CONFLICT(agent_id,session_id) DO NOTHING",(&stamp,&stamp,aid,turn,&project,&chat)))?;
        writes.append((
            "DELETE FROM studio_cli_turns WHERE agent_id=? AND turn=? AND project=? AND chat=?",
            (aid, turn, project, chat),
        ))?;
    } else {
        writes.append((
            "DELETE FROM studio_cli_turns WHERE agent_id=? AND turn=?",
            (aid, turn),
        ))?;
    }
    Ok(writes)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_read, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_writes, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_drop, m)?)?;
    m.add_function(wrap_pyfunction!(agent_chat_listing, m)?)?;
    m.add_function(wrap_pyfunction!(agent_chat_insert, m)?)?;
    m.add_function(wrap_pyfunction!(agent_chat_state, m)?)?;
    m.add_function(wrap_pyfunction!(cli_turn_open, m)?)?;
    m.add_function(wrap_pyfunction!(cli_turn_end, m)?)?;
    Ok(())
}
