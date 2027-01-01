//! Видимые вкладки и уведомления об изменениях совместного доступа.
use crate::project_membership::member_assign;
use crate::project_records::workspace_rows;
use crate::sqlite::{Db, Obj};
use crate::tab_state::workspace_view;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::collections::{HashMap, HashSet};
type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn workspace_snapshot<'py>(db: &Obj<'py>, uid: i64, now: &Obj<'py>) -> PyResult<Dict<'py>> {
    // Одна выборка на панель, закреплённые проекты, место и все вкладки.
    let rights = db.run(
        "SELECT id, NULL, 1 FROM agents WHERE user_id=?1 UNION ALL \
        SELECT m.agent_id, m.project, 0 FROM project_members m JOIN agents a ON a.id=m.agent_id \
        JOIN users u ON u.id=a.user_id WHERE m.user_id=?1 AND u.disabled=0 \
        AND a.platform IS NOT 'android' AND (m.expires IS NULL OR m.expires>?2)",
        (uid, now),
    )?;
    let mut owners = HashSet::new();
    let mut shared: HashMap<i64, HashSet<String>> = HashMap::new();
    for row in rights.try_iter()? {
        let row = row?;
        let aid = row.get_item(0)?.extract::<i64>()?;
        let pid = row.get_item(1)?;
        if row.get_item(2)?.is_truthy()? {
            owners.insert(aid);
        } else {
            shared.entry(aid).or_default().insert(pid.extract()?);
        }
    }
    let (place, rows) = workspace_rows(db, uid)?;
    workspace_view(&place, &rows, |aid, pid| {
        let Some(aid) = aid.extract::<Option<i64>>()? else {
            return Ok(false);
        };
        if owners.contains(&aid) {
            return Ok(true);
        }
        let Some(projects) = shared.get(&aid) else {
            return Ok(false);
        };
        let Some(pid) = pid.filter(|p| !p.is_none()) else {
            return Ok(true);
        };
        Ok(pid.extract::<&str>().is_ok_and(|s| projects.contains(s)))
    })
}

#[pyfunction]
pub(super) fn workspace_member_event<'py>(
    request: &Obj<'py>,
    row: &Obj<'py>,
    kind: &str,
    services: Triple<'py>,
) -> PyResult<()> {
    let (client, record, bridge) = services;
    let py = request.py();
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let ip = client.call1((request,))?;
    let details = obj!(py,"digest"=>state.getattr("digest")?,"ip"=>&ip);
    record.call((&uid, format!("project_member_{kind}")), Some(&details))?;
    let details = obj!(py,"device"=>bridge.call_method1("device",(request,))?,"ip"=>ip);
    bridge.call_method(
        "record",
        (
            uid,
            row.get_item("id")?,
            row.get_item("name")?,
            format!("member_{kind}"),
        ),
        Some(&details),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_member_left<'py>(
    request: &Obj<'py>,
    aid: i64,
    row: &Obj<'py>,
    grants: &Obj<'py>,
    hooks: Four<'py>,
    member: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<usize> {
    let py = request.py();
    if !grants.is_truthy()? {
        let detail =
            obj!(py,"code"=>"not_found","message"=>"нет такого компьютера","computer"=>true);
        return Err(PyErr::from_value(error.call1((404, detail))?));
    }
    let (wake, client, record, bridge) = hooks;
    wake.call1((grants,))?;
    let state = request.getattr("state")?;
    let details = obj!(py,"digest"=>state.getattr("digest")?,"ip"=>client.call1((request,))?);
    record.call(
        (state.getattr("user")?.getattr("id")?, "project_leave"),
        Some(&details),
    )?;
    bridge.call_method(
        "record",
        (
            row.get_item("user_id")?,
            aid,
            row.get_item("name")?,
            "member_remove",
        ),
        Some(&obj!(py,"device"=>member)),
    )?;
    grants.len()
}

#[pyfunction]
pub(super) fn workspace_member_add<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    target: (i64, Obj<'py>),
    body: &Obj<'py>,
    terms: &Dict<'py>,
    links: &Dict<'py>,
    services: Four<'py>,
) -> PyResult<(i64, bool)> {
    let (aid, pid) = target;
    let (limit, clock, expire, error) = services;
    let link = links.get_item(aid)?;
    let ready = match link {
        Some(link) if !link.is_none() => link
            .getattr("hello")?
            .call_method1("get", ("project_sharing",))?
            .is_truthy()?,
        _ => false,
    };
    if !ready {
        let detail = obj!(db.py(),"code"=>"unsupported","message"=>"обновите мост на компьютере до 0.19.0 для совместной работы");
        return Err(PyErr::from_value(error.call1((409, detail))?));
    }
    limit.call1((request,))?;
    let owner = request
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?
        .extract()?;
    if let Some(pair) = member_assign(db, owner, aid, &pid, body, terms, (clock, expire))? {
        return Ok(pair);
    }
    let detail = obj!(db.py(),"code"=>"member","message"=>"укажите логин или email другого активного пользователя Студии");
    Err(PyErr::from_value(error.call1((422, detail))?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_member_event, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_member_left, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_member_add, m)?)?;
    Ok(())
}
