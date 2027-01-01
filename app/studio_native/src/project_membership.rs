//! Права участников, выдачи владельца и область запроса к мосту.
use crate::{
    agent_exchange::agent_shared_args,
    project_grants::{grant_create, grant_query, grant_update, grant_visible, revoke_previews},
    share_folders::project_members,
    sqlite::{Db, Obj},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Change<'py> = (bool, (&'static str, Bound<'py, PyTuple>));

#[pyfunction]
pub(super) fn member_projects<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    aid: &Obj<'py>,
    live: &str,
    now: &Obj<'py>,
) -> PyResult<List<'py>> {
    let absent = db.py().None().into_bound(db.py());
    let (sql, args) = grant_query(uid, aid, &absent, live, now)?;
    let result = PyList::empty(db.py());
    for row in db.run(&sql, args)?.try_iter()? {
        result.append(row?.get_item(0)?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn member_project_role<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    live: &str,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if pid.is_none() {
        return Ok(None);
    }
    let (sql, args) = grant_query(uid, aid, pid, live, &now.call0()?)?;
    let row = db.one(&sql, args)?;
    if row.is_none() {
        Ok(None)
    } else {
        Ok(Some(row.get_item(0)?))
    }
}

#[pyfunction]
pub(super) fn member_agent<'py>(
    db: &Obj<'py>,
    uid: i64,
    aid: i64,
    pid: &Obj<'py>,
    shared: bool,
    projects: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT id, user_id, name, has_pin, platform FROM agents WHERE id = ?",
        (aid,),
    )?;
    Ok(grant_visible(&row, uid, aid, pid, shared, projects)?.then_some(row))
}

#[pyfunction]
pub(super) fn member_listing<'py>(
    db: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    live: &str,
    now: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let rows = db.run(
        &format!("SELECT u.id, u.login, u.disabled, m.role, m.expires FROM project_members m JOIN users u ON u.id = m.user_id \
         WHERE m.agent_id = ? AND m.project = ? AND {live} ORDER BY u.login"),(aid,pid,now))?;
    project_members(&rows)
}

#[pyfunction]
pub(super) fn owner_grants<'py>(db: &Obj<'py>, owner: i64) -> PyResult<List<'py>> {
    let rows = db.run(
        "SELECT m.agent_id, m.project, m.user_id FROM project_members m JOIN agents a ON a.id = m.agent_id \
        WHERE a.user_id = ?", (owner,))?;
    let out = PyList::empty(db.py());
    for row in rows.try_iter()? {
        let row = row?;
        out.append((row.get_item(0)?, row.get_item(1)?, row.get_item(2)?))?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn member_assign<'py>(
    db: &Obj<'py>,
    owner: i64,
    aid: i64,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    terms: &Dict<'py>,
    hooks: (Obj<'py>, Obj<'py>),
) -> PyResult<Option<(i64, bool)>> {
    let (now, expire) = hooks;
    let identity = body
        .getattr("login")?
        .call_method0("strip")?
        .call_method0("lower")?;
    let user = db.one(
        "SELECT id FROM users WHERE (login = ? OR email = ?) AND disabled = 0",
        (&identity, &identity),
    )?;
    if user.is_none() {
        return Ok(None);
    }
    let uid = user.get_item("id")?.extract::<i64>()?;
    if uid == owner {
        return Ok(None);
    }
    let stamp = now.call0()?.extract::<f64>()?;
    expire.call0()?;
    let (sql, args) = grant_create(aid, pid, uid, stamp, body, terms)?;
    let created = db.run(sql, args)?.getattr("rowcount")?.is_truthy()?;
    Ok(Some((uid, created)))
}

#[pyfunction]
pub(super) fn member_role_change<'py>(
    db: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    uid: i64,
    role: &str,
) -> PyResult<Option<Change<'py>>> {
    let row = db.one(
        "SELECT role, created, expires FROM project_members WHERE agent_id = ? AND project = ? AND user_id = ?",
        (aid,pid,uid))?;
    if row.is_none() {
        return Ok(None);
    }
    // Повышение проверяет мост. После ожидания запрос должен по-прежнему относиться к той же выдаче.
    grant_update(aid, pid, uid, role, &row).map(Some)
}

#[pyfunction]
pub(super) fn member_notify_revoked<'py>(
    grants: &Obj<'py>,
    pdfs: &Dict<'py>,
    views: &Dict<'py>,
    watchers: &Dict<'py>,
) -> PyResult<()> {
    for q in revoke_previews(grants, pdfs, views, watchers)?.iter() {
        q.call_method1("put_nowait", (("ping", grants.py().None()),))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn member_request_scope<'py>(
    args: &Dict<'py>,
    agent: &Obj<'py>,
    uid: i64,
    pid: &Obj<'py>,
    op: &str,
    access: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if agent.get_item("user_id")?.eq(uid)? {
        return Ok(None);
    }
    let aid = agent.get_item("id")?;
    let scope = access.call_method1("projects", (uid, &aid))?;
    let viewer = access.call_method1("role", (uid, aid, pid))?.eq("viewer")?;
    agent_shared_args(args, &scope, pid, op, viewer, &access.getattr("READ_OPS")?)?;
    Ok(Some(scope))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(member_projects, m)?)?;
    m.add_function(wrap_pyfunction!(member_project_role, m)?)?;
    m.add_function(wrap_pyfunction!(member_agent, m)?)?;
    m.add_function(wrap_pyfunction!(member_listing, m)?)?;
    m.add_function(wrap_pyfunction!(owner_grants, m)?)?;
    m.add_function(wrap_pyfunction!(member_assign, m)?)?;
    m.add_function(wrap_pyfunction!(member_role_change, m)?)?;
    m.add_function(wrap_pyfunction!(member_notify_revoked, m)?)?;
    m.add_function(wrap_pyfunction!(member_request_scope, m)?)?;
    Ok(())
}
