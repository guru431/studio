//! Правила доступа к подключениям и проектам, отзыв выдач и пробуждение потоков.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::history_queries::marks;
use std::collections::{BTreeSet, HashSet};

fn open_rule(item: &str, tool: &str) -> String {
    format!(
        "(NOT EXISTS (SELECT 1 FROM access_rules r WHERE r.kind = ? AND r.item_id = {item} AND r.tool = {tool}) \
        OR EXISTS (SELECT 1 FROM access_rules r JOIN access_rule_groups g ON g.rule_id = r.id \
        JOIN access_group_members m ON m.group_id = g.group_id \
        WHERE r.kind = ? AND r.item_id = {item} AND r.tool = {tool} AND m.user_id = ?))"
    )
}

#[pyfunction]
pub(super) fn access_query<'py>(
    uid: &Value<'py>,
    kind: &Value<'py>,
    item: &Value<'py>,
    tool: &Value<'py>,
) -> PyResult<(String, Tuple<'py>)> {
    let clause = open_rule("?", "?");
    let empty = pyo3::types::PyString::new(uid.py(), "").into_any();
    let mut args = vec![kind, item, &empty, kind, item, &empty, uid];
    let mut sql = format!("SELECT {clause}");
    if !tool.is_none() {
        args.extend([kind, item, tool, kind, item, tool, uid]);
        sql.push_str(" AND ");
        sql.push_str(&clause);
    }
    Ok((sql, PyTuple::new(uid.py(), args)?))
}

#[pyfunction]
pub(super) fn access_predicate<'py>(
    uid: &Value<'py>,
    kind: &Value<'py>,
    column: &str,
) -> PyResult<(String, Tuple<'py>)> {
    Ok((
        open_rule(column, "''"),
        (kind, kind, uid).into_pyobject(uid.py())?,
    ))
}

#[pyfunction]
pub(super) fn access_ids(ids: Vec<i64>, members: bool) -> (Option<String>, Vec<i64>) {
    let unique = ids.into_iter().collect::<BTreeSet<_>>();
    let table = if members { "users" } else { "access_groups" };
    let sql = (!unique.is_empty()).then(|| {
        format!(
            "SELECT count(*) FROM {table} WHERE id IN ({})",
            marks(unique.len(), ",")
        )
    });
    (sql, unique.into_iter().collect())
}

#[pyfunction]
pub(super) fn access_rule_ids(rows: &Value<'_>) -> PyResult<Option<Vec<i64>>> {
    let mut ids = None;
    for row in rows.try_iter()? {
        let id = row?.get_item(0)?;
        let groups = ids.get_or_insert_with(Vec::new);
        if !id.is_none() {
            groups.push(id.extract()?);
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(super) fn grant_query<'py>(
    uid: &Value<'py>,
    aid: &Value<'py>,
    pid: &Value<'py>,
    live: &str,
    now: &Value<'py>,
) -> PyResult<(String, Tuple<'py>)> {
    let base = " FROM project_members m JOIN agents a ON a.id = m.agent_id JOIN users u ON u.id = a.user_id \
              WHERE m.user_id = ? AND m.agent_id = ?";
    let py = uid.py();
    let (select, project, args) = if pid.is_none() {
        ("m.project", "", (uid, aid, now).into_pyobject(py)?)
    } else {
        (
            "m.role",
            " AND m.project = ?",
            (uid, aid, pid, now).into_pyobject(py)?,
        )
    };
    Ok((
        format!("SELECT {select}{base}{project} AND u.disabled = 0 AND {live}"),
        args,
    ))
}

#[pyfunction]
pub(super) fn grant_visible(
    row: &Value<'_>,
    uid: i64,
    aid: i64,
    pid: &Value<'_>,
    shared: bool,
    projects: &Value<'_>,
) -> PyResult<bool> {
    if row.is_none() {
        return Ok(false);
    }
    if row.get_item("user_id")?.eq(uid)? {
        return Ok(true);
    }
    if row.get_item("platform")?.eq("android")? || (pid.is_none() && !shared) {
        return Ok(false);
    }
    let allowed = projects.call1((uid, aid))?;
    if pid.is_none() {
        allowed.is_truthy()
    } else {
        allowed.contains(pid)
    }
}

type Query<'py> = (&'static str, Tuple<'py>);
#[pyfunction]
pub(super) fn grant_create<'py>(
    aid: i64,
    pid: &Value<'py>,
    uid: i64,
    now: f64,
    body: &Value<'py>,
    terms: &Dict<'py>,
) -> PyResult<Query<'py>> {
    let term = body.getattr("term")?;
    let expires = if term.is_none() {
        None
    } else {
        Some(now + terms.as_any().get_item(term)?.extract::<f64>()?)
    };
    Ok((
        "INSERT INTO project_members(agent_id, project, user_id, created, role, expires) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
        (aid, pid, uid, now, body.getattr("role")?, expires).into_pyobject(pid.py())?,
    ))
}

#[pyfunction]
pub(super) fn grant_update<'py>(
    aid: i64,
    pid: &Value<'py>,
    uid: i64,
    role: &str,
    current: &Value<'py>,
) -> PyResult<(bool, Query<'py>)> {
    let prior = current.get_item(0)?;
    let confirm = role == "editor" && !prior.eq("editor")?;
    let args = (
        role,
        aid,
        pid,
        uid,
        prior,
        current.get_item(1)?,
        current.get_item(2)?,
    )
        .into_pyobject(pid.py())?;
    Ok((
        confirm,
        (
            "UPDATE project_members SET role = ? WHERE agent_id = ? AND project = ? AND user_id = ? \
        AND role = ? AND created = ? AND expires IS ?",
            args,
        ),
    ))
}

#[pyfunction]
pub(super) fn revoke_grants<'py>(grants: &Value<'py>) -> PyResult<List<'py>> {
    let result = PyList::empty(grants.py());
    for grant in grants.try_iter()? {
        let grant = grant?;
        for table in ["project_members", "code_member_tabs", "chat_shares"] {
            result.append((
                format!("DELETE FROM {table} WHERE agent_id = ? AND project = ? AND user_id = ?"),
                &grant,
            ))?;
        }
        result.append(("UPDATE code_place SET agent_id = NULL, project = NULL WHERE user_id = ? AND agent_id = ? AND project = ?",
            (grant.get_item(2)?,grant.get_item(0)?,grant.get_item(1)?)))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn revoke_previews<'py>(
    grants: &Value<'py>,
    pdfs: &Dict<'py>,
    views: &Dict<'py>,
    watchers: &Dict<'py>,
) -> PyResult<List<'py>> {
    let mut computers = HashSet::new();
    for grant in grants.try_iter()? {
        let grant = grant?;
        let aid = grant.get_item(0)?.extract::<i64>()?;
        let pid = grant.get_item(1)?;
        let uid = grant.get_item(2)?;
        computers.insert(aid);
        if let Some(pdf) = pdfs.get_item(&uid)? {
            let key = pdf.get_item(0)?;
            if key.get_item(0)?.eq(aid)? && key.get_item(1)?.eq(&pid)? {
                pdfs.del_item(&uid)?;
            }
        }
        if let Some(view) = views.get_item(&uid)? {
            if view.get_item(2)?.eq(aid)? && view.get_item(3)?.eq(&pid)? {
                views.del_item(&uid)?;
            }
        }
    }
    let out = PyList::empty(grants.py());
    for (key, queues) in watchers {
        if computers.contains(&key.get_item(0)?.extract::<i64>()?) {
            for q in queues.try_iter()? {
                let q = q?;
                if !q.call_method0("full")?.is_truthy()? {
                    out.append(q)?;
                }
            }
        }
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(access_query, m)?)?;
    m.add_function(wrap_pyfunction!(access_predicate, m)?)?;
    m.add_function(wrap_pyfunction!(access_ids, m)?)?;
    m.add_function(wrap_pyfunction!(access_rule_ids, m)?)?;
    m.add_function(wrap_pyfunction!(grant_query, m)?)?;
    m.add_function(wrap_pyfunction!(grant_visible, m)?)?;
    m.add_function(wrap_pyfunction!(grant_create, m)?)?;
    m.add_function(wrap_pyfunction!(grant_update, m)?)?;
    m.add_function(wrap_pyfunction!(revoke_grants, m)?)?;
    m.add_function(wrap_pyfunction!(revoke_previews, m)?)?;
    Ok(())
}
