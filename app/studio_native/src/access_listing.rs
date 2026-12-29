//! Resolve stored grants using the same predicates as filtered listings.
use crate::project_grants::{access_query, access_rule_ids};
use crate::sqlite::{Db, Obj};
use crate::user_settings::{access_groups, access_tools};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn access_forward(db: &Obj<'_>, script: &str) -> PyResult<usize> {
    let n = db
        .one("SELECT count(*) FROM access_rollback", ())?
        .get_item(0)?
        .extract()?;
    if n > 0 {
        db.call_method1("executescript", (script,))?;
    }
    Ok(n)
}

#[pyfunction]
fn access_admin(db: &Obj<'_>, uid: &Obj<'_>) -> PyResult<bool> {
    let row = db.one("SELECT is_admin FROM users WHERE id = ?", (uid,))?;
    Ok(!row.is_none() && row.get_item("is_admin")?.is_truthy()?)
}

#[pyfunction]
pub(super) fn access_open<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    item: &Obj<'py>,
    tool: &Obj<'py>,
) -> PyResult<bool> {
    let (query, args) = access_query(uid, kind, item, tool)?;
    db.one(&query, args)?.get_item(0)?.is_truthy()
}

#[pyfunction]
fn access_group_list<'py>(db: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    access_groups(&db.run("SELECT g.id, g.name, g.system_key, m.user_id FROM access_groups g \
        LEFT JOIN access_group_members m ON m.group_id=g.id ORDER BY g.name COLLATE NOCASE, g.id, m.user_id",())?)
}

#[pyfunction]
fn access_memberships(db: &Obj<'_>, uid: &Obj<'_>) -> PyResult<Vec<i64>> {
    db.run(
        "SELECT group_id FROM access_group_members WHERE user_id = ? ORDER BY group_id",
        (uid,),
    )?
    .try_iter()?
    .map(|r| r?.get_item(0)?.extract())
    .collect()
}

#[pyfunction]
fn access_system_member(db: &Obj<'_>, uid: &Obj<'_>, key: &Obj<'_>) -> PyResult<bool> {
    Ok(!db
        .one(
            "SELECT 1 FROM access_group_members m JOIN access_groups g ON g.id = m.group_id \
        WHERE m.user_id = ? AND g.system_key = ?",
            (uid, key),
        )?
        .is_none())
}

#[pyfunction]
fn access_group_rule<'py>(
    db: &Obj<'py>,
    kind: &Obj<'py>,
    item: &Obj<'py>,
    tool: &Obj<'py>,
) -> PyResult<Option<Vec<i64>>> {
    access_rule_ids(&db.run(
        "SELECT g.group_id FROM access_rules r LEFT JOIN access_rule_groups g ON g.rule_id = r.id \
        WHERE r.kind = ? AND r.item_id = ? AND r.tool = ? ORDER BY g.group_id",
        (kind, item, tool),
    )?)
}

#[pyfunction]
fn access_server_rules<'py>(db: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    access_tools(&db.run("SELECT r.tool, g.group_id FROM access_rules r LEFT JOIN access_rule_groups g ON r.id=g.rule_id \
        WHERE r.kind='mcp' AND r.item_id=? AND r.tool!='' ORDER BY r.tool, g.group_id",(sid,))?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(access_forward, m)?)?;
    m.add_function(wrap_pyfunction!(access_admin, m)?)?;
    m.add_function(wrap_pyfunction!(access_open, m)?)?;
    m.add_function(wrap_pyfunction!(access_group_list, m)?)?;
    m.add_function(wrap_pyfunction!(access_memberships, m)?)?;
    m.add_function(wrap_pyfunction!(access_system_member, m)?)?;
    m.add_function(wrap_pyfunction!(access_group_rule, m)?)?;
    m.add_function(wrap_pyfunction!(access_server_rules, m)?)?;
    Ok(())
}
