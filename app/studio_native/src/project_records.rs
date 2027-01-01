//! Записи проектов, вкладки участников и независимые отметки просмотра на общем соединении.
use crate::{
    account_changes::agent_replacement_writes,
    agent_feed::activity_grants,
    bridge_lifecycle::bridge_unread,
    project_grants::revoke_grants,
    project_state::workspace_stale,
    sqlite::{Db, Obj, apply},
    tab_state::workspace_doc,
    workspace_actions::{agent_chat_listing, workspace_drop, workspace_read, workspace_writes},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
fn workspace_load<'py>(db: &Obj<'py>, uid: i64, allowed: &Obj<'py>) -> PyResult<Dict<'py>> {
    let (place, rows) = workspace_rows(db, uid)?;
    workspace_doc(&place, &rows, allowed)
}

pub(super) fn workspace_rows<'py>(db: &Obj<'py>, uid: i64) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let place = db.one("SELECT panel_id, agent_id, project, view, pinned_projects FROM code_place WHERE user_id = ?", (uid,))?;
    let rows = db.run(
        "SELECT agent_id, project, tabs, active, touched, rowid AS position FROM code_tabs WHERE user_id = ? \
         UNION ALL SELECT agent_id, project, tabs, active, touched, rowid FROM code_member_tabs \
         WHERE user_id = ? ORDER BY touched DESC, position DESC", (uid, uid))?;
    Ok((place, rows))
}

#[pyfunction]
pub(super) fn workspace_change<'py>(
    db: &Obj<'py>,
    uid: i64,
    body: &Obj<'py>,
    member: bool,
    now: &Obj<'py>,
    tabs: usize,
    projects: usize,
) -> PyResult<()> {
    let row = if let Some((sql, params)) = workspace_read(uid, body, member)? {
        db.one(&sql, params)?
    } else {
        db.py().None().into_bound(db.py())
    };
    let (writes, prune) = workspace_writes(uid, body, member, &row, now, tabs, projects)?;
    apply(db, writes)?;
    if let Some((sql, params)) = prune {
        let old = db.run(sql, params)?;
        for (remove, args) in workspace_stale(&old, uid.into_pyobject(db.py())?.as_any())? {
            db.run(&remove, args)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn workspace_forget_chat<'py>(db: &Obj<'py>, aid: i64, pid: &str, chat: &str) -> PyResult<()> {
    let rows = db.run("SELECT user_id, tabs, active, 0 AS member FROM code_tabs WHERE agent_id=?1 AND project=?2 \
                       UNION ALL SELECT user_id, tabs, active, 1 FROM code_member_tabs WHERE agent_id=?1 AND project=?2",
                       (aid,pid))?;
    apply(db, workspace_drop(aid, pid, chat, &rows)?)
}

#[pyfunction]
pub(super) fn agent_chat_index<'py>(
    db: &Obj<'py>,
    uid: i64,
    aid: i64,
    pid: String,
    data: &Obj<'py>,
    include_studio: bool,
    access: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let rows = db.run("SELECT project, session_id, state, created, updated, engine, origin, new_draft FROM code_chats \
        WHERE agent_id = ? AND user_id = ? AND project = ?", (aid, uid, &pid))?;
    let (result, update) = agent_chat_listing(data, &rows, (aid, pid), include_studio, access)?;
    if let Some((sql, params)) = update {
        db.run(sql, params)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn agent_forget_chat(
    db: &Obj<'_>,
    uid: i64,
    aid: i64,
    pid: &str,
    chat: &str,
    drop: &Obj<'_>,
    forget: &Obj<'_>,
) -> PyResult<()> {
    db.run("DELETE FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ? AND session_id = ?",
        (uid,aid,pid,chat))?;
    db.run(
        "DELETE FROM chat_shares WHERE agent_id = ? AND project = ? AND session_id = ?",
        (aid, pid, chat),
    )?;
    drop.call1((aid, pid, chat))?;
    forget.call1((aid, chat))?;
    Ok(())
}

#[pyfunction]
pub(super) fn project_drop_grants(db: &Obj<'_>, grants: &Obj<'_>) -> PyResult<()> {
    apply(db, revoke_grants(grants)?)
}

#[pyfunction]
pub(super) fn project_expire_grants<'py>(db: &Obj<'py>, now: f64) -> PyResult<List<'py>> {
    let grants = PyList::empty(db.py());
    let rows = db.run(
        "SELECT agent_id, project, user_id FROM project_members WHERE expires <= ?",
        (now,),
    )?;
    for row in rows.try_iter()? {
        let row = row?;
        grants.append((row.get_item(0)?, row.get_item(1)?, row.get_item(2)?))?;
    }
    project_drop_grants(db, &grants)?;
    Ok(grants)
}

#[pyfunction]
pub(super) fn project_revoke_grant(db: &Obj<'_>, aid: i64, pid: &str, uid: i64) -> PyResult<bool> {
    let grant = (aid, pid, uid);
    let row = db.one(
        "SELECT 1 FROM project_members WHERE agent_id = ? AND project = ? AND user_id = ?",
        grant,
    )?;
    project_drop_grants(db, PyList::new(db.py(), [grant])?.as_any())?;
    Ok(!row.is_none())
}

#[pyfunction]
pub(super) fn project_leave_grants<'py>(
    db: &Obj<'py>,
    aid: i64,
    uid: i64,
) -> PyResult<(Obj<'py>, List<'py>)> {
    let row = db.one(
        "SELECT id, user_id, name FROM agents WHERE id = ? AND user_id != ?",
        (aid, uid),
    )?;
    let grants = PyList::empty(db.py());
    if !row.is_none() {
        let members = db.run(
            "SELECT project FROM project_members WHERE agent_id = ? AND user_id = ?",
            (aid, uid),
        )?;
        for member in members.try_iter()? {
            grants.append((aid, member?.get_item(0)?, uid))?;
        }
        project_drop_grants(db, &grants)?;
    }
    Ok((row, grants))
}

#[pyfunction]
pub(super) fn project_revoked_agents<'py>(
    db: &Obj<'py>,
    uid: i64,
    grants: &Obj<'py>,
) -> PyResult<List<'py>> {
    let computers = PyDict::new(db.py());
    for row in db
        .run("SELECT id, name FROM agents WHERE user_id = ?", (uid,))?
        .try_iter()?
    {
        let row = row?;
        computers.set_item(row.get_item("id")?, row)?;
    }
    let out = PyList::empty(db.py());
    for grant in grants.try_iter()? {
        out.append(computers.as_any().get_item(grant?.get_item(0)?)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn project_present(found: &Dict<'_>, pid: &Obj<'_>) -> PyResult<bool> {
    if let Some(items) = found.get_item("items")? {
        for item in items.try_iter()? {
            if let Ok(entry) = item?.cast::<PyDict>() {
                if entry.call_method1("get", ("pid",))?.eq(pid)? {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

#[pyfunction]
#[pyo3(signature=(db,aid,pid,uid,marks,*,models=false))]
pub(super) fn agent_mark_read<'py>(
    db: &Obj<'py>,
    aid: i64,
    pid: &str,
    uid: i64,
    marks: &Obj<'py>,
    models: bool,
) -> PyResult<()> {
    // Одна пара ревизий для двух записей. Общий флаг ещё нужен при откате.
    for mark in marks.try_iter()? {
        let mark = mark?;
        let (chat, revision) = if models {
            (mark.getattr("chat")?, mark.getattr("attention")?)
        } else {
            mark.extract::<(Obj<'py>, Obj<'py>)>()?
        };
        db.run("INSERT INTO code_attention_seen(agent_id, chat, user_id, revision) \
            SELECT agent_id, chat, ?, revision FROM code_attention WHERE agent_id = ? AND project = ? \
            AND chat = ? AND revision = ? ON CONFLICT(agent_id, chat, user_id) \
            DO UPDATE SET revision = excluded.revision", (uid,aid,pid,&chat,&revision))?;
        db.run(
            "UPDATE code_attention SET seen = 1 WHERE agent_id = ? AND project = ? AND chat = ? \
            AND revision = ?",
            (aid, pid, chat, revision),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn agent_unread<'py>(
    db: &Obj<'py>,
    aid: i64,
    uid: i64,
    since: Option<&Dict<'py>>,
) -> PyResult<List<'py>> {
    let rows = db.all("SELECT c.project, c.chat, c.revision, c.finished FROM code_attention c LEFT JOIN code_attention_seen s \
        ON s.agent_id = c.agent_id AND s.chat = c.chat AND s.user_id = ? AND s.revision = c.revision \
        WHERE c.agent_id = ? AND s.user_id IS NULL ORDER BY c.finished DESC", (uid,aid))?;
    bridge_unread(rows.cast()?, since)
}

#[pyfunction]
pub(super) fn agent_activity_scope<'py>(
    db: &Obj<'py>,
    aid: i64,
    uid: i64,
    allowed: Option<Vec<String>>,
    studio: bool,
) -> PyResult<(List<'py>, Bound<'py, PySet>)> {
    let since = if let Some(allowed) = allowed {
        let rows = db.all(
            "SELECT project, created FROM project_members WHERE agent_id = ? AND user_id = ?",
            (aid, uid),
        )?;
        Some(activity_grants(rows.cast()?, allowed)?)
    } else {
        None
    };
    let hidden = PySet::empty(db.py())?;
    if !studio {
        for row in db
            .run(
                "SELECT session_id FROM code_chats WHERE agent_id=? AND engine='studio'",
                (aid,),
            )?
            .try_iter()?
        {
            hidden.add(row?.get_item(0)?)?;
        }
    }
    Ok((agent_unread(db, aid, uid, since.as_ref())?, hidden))
}

#[pyfunction]
pub(super) fn agent_inventory<'py>(db: &Obj<'py>, uid: i64, details: bool) -> PyResult<Obj<'py>> {
    let (columns, order) = if details {
        (
            "id, user_id, name, has_pin, cc_version, projects_root, created, last_seen, platform",
            "created, id",
        )
    } else {
        ("id, name, user_id, has_pin", "id")
    };
    db.all(
        &format!(
            "SELECT {columns} FROM agents WHERE user_id = ? OR id IN \
        (SELECT m.agent_id FROM project_members m JOIN agents a ON a.id = m.agent_id \
        JOIN users u ON u.id = a.user_id WHERE m.user_id = ? AND u.disabled = 0) ORDER BY {order}"
        ),
        (uid, uid),
    )
}

#[pyfunction]
pub(super) fn agent_replace_device<'py>(
    db: &Obj<'py>,
    uid: i64,
    aid: i64,
    new_id: &Obj<'py>,
    replace: bool,
) -> PyResult<List<'py>> {
    if new_id.eq(aid)? {
        return Err(PyValueError::new_err((
            422,
            "same",
            "выберите новый компьютер",
        )));
    }
    let sql = "SELECT id, name, key_hash, has_pin, projects_root, cc_version, last_seen, platform FROM agents \
               WHERE id = ? AND user_id = ?";
    let old = db.one(sql, (aid, uid))?;
    let new = db.one(sql, (new_id, uid))?;
    if old.is_none() || new.is_none() {
        return Err(PyValueError::new_err((
            404,
            "not_found",
            "нет такого компьютера",
        )));
    }
    if old.get_item("platform")?.eq("android")? || new.get_item("platform")?.eq("android")? {
        return Err(PyValueError::new_err((
            409,
            "unsupported",
            "Привязку телефона нельзя переносить",
        )));
    }
    if replace {
        apply(db, agent_replacement_writes(aid, &new)?)?;
    }
    PyList::new(db.py(), [old, new])
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_load, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_change, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_forget_chat, m)?)?;
    m.add_function(wrap_pyfunction!(agent_chat_index, m)?)?;
    m.add_function(wrap_pyfunction!(agent_forget_chat, m)?)?;
    m.add_function(wrap_pyfunction!(project_drop_grants, m)?)?;
    m.add_function(wrap_pyfunction!(project_expire_grants, m)?)?;
    m.add_function(wrap_pyfunction!(project_revoke_grant, m)?)?;
    m.add_function(wrap_pyfunction!(project_leave_grants, m)?)?;
    m.add_function(wrap_pyfunction!(project_revoked_agents, m)?)?;
    m.add_function(wrap_pyfunction!(project_present, m)?)?;
    m.add_function(wrap_pyfunction!(agent_mark_read, m)?)?;
    m.add_function(wrap_pyfunction!(agent_unread, m)?)?;
    m.add_function(wrap_pyfunction!(agent_activity_scope, m)?)?;
    m.add_function(wrap_pyfunction!(agent_inventory, m)?)?;
    m.add_function(wrap_pyfunction!(agent_replace_device, m)?)?;
    Ok(())
}
