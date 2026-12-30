//! Group membership and scoped access rules. Nested updates keep the caller's transaction.
use crate::project_grants::access_ids;
use crate::sqlite::{Db, Obj, write_nested};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn reject<T>(bad: &Obj<'_>, code: &str, message: &str, status: u16) -> PyResult<T> {
    Err(PyErr::from_value(bad.call1((code, message, status))?))
}

fn group<'py>(db: &Obj<'py>, gid: i64, bad: &Obj<'_>) -> PyResult<Obj<'py>> {
    let row = db.one(
        "SELECT name, system_key FROM access_groups WHERE id = ?",
        (gid,),
    )?;
    if row.is_none() {
        return reject(bad, "gone", "такой группы нет", 404);
    }
    Ok(row)
}

#[pyfunction]
fn access_save_group<'py>(
    db: &Obj<'py>,
    gid: Option<i64>,
    name: &Obj<'py>,
    now: &Obj<'py>,
    bad: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    if let Some(id) = gid {
        if !group(db, id, bad)?.get_item("system_key")?.is_none() {
            return reject(
                bad,
                "group",
                "Название встроенной группы изменить нельзя",
                409,
            );
        }
    }
    // SQLite NOCASE alone does not fold Cyrillic.
    let key = name.call_method0("casefold")?;
    if !db
        .one(
            "SELECT 1 FROM access_groups WHERE name_key = ? AND id IS NOT ?",
            (&key, gid),
        )?
        .is_none()
    {
        return reject(bad, "taken", "группа с таким именем уже есть", 409);
    }
    let mut members = Vec::<i64>::new();
    let id = match gid {
        Some(id) => {
            db.run(
                "UPDATE access_groups SET name = ?, name_key = ? WHERE id = ?",
                (name, key, id),
            )?;
            let rows = db.run(
                "SELECT user_id FROM access_group_members WHERE group_id = ? ORDER BY user_id",
                (id,),
            )?;
            for row in rows.try_iter()? {
                members.push(row?.get_item(0)?.extract()?);
            }
            id
        }
        None => db
            .run(
                "INSERT INTO access_groups(name, name_key, created) VALUES (?, ?, ?)",
                (name, key, now.call0()?),
            )?
            .getattr("lastrowid")?
            .extract()?,
    };
    Ok(obj!(db.py(), "id"=>id, "name"=>name, "members"=>members))
}

#[pyfunction]
fn access_delete_group(db: &Obj<'_>, gid: i64, bad: &Obj<'_>) -> PyResult<()> {
    if !group(db, gid, bad)?.get_item("system_key")?.is_none() {
        return reject(bad, "group", "Встроенную группу удалить нельзя", 409);
    }
    let last = db.one("SELECT 1 FROM kb_rules r WHERE r.group_id = ? AND NOT EXISTS \
                       (SELECT 1 FROM kb_rules other WHERE other.kb_id = r.kb_id AND other.group_id <> ?) LIMIT 1",
                      (gid, gid))?;
    if !last.is_none() {
        return reject(
            bad,
            "group",
            "Сначала измените доступ к базе знаний, ограниченной только этой группой",
            409,
        );
    }
    db.run("DELETE FROM access_groups WHERE id = ?", (gid,))?;
    Ok(())
}

fn checked(db: &Obj<'_>, ids: Vec<i64>, members: bool, bad: &Obj<'_>) -> PyResult<Vec<i64>> {
    let (sql, wanted) = access_ids(ids, members);
    if let Some(sql) = sql {
        if db.one(&sql, &wanted)?.get_item(0)?.ne(wanted.len())? {
            return if members {
                reject(bad, "user", "такой учётки нет", 422)
            } else {
                reject(bad, "group", "такой группы нет", 422)
            };
        }
    }
    Ok(wanted)
}

#[pyfunction]
fn access_set_members<'py>(
    db: &Obj<'py>,
    gid: i64,
    ids: Vec<i64>,
    bad: &Obj<'_>,
) -> PyResult<Bound<'py, PyDict>> {
    let row = group(db, gid, bad)?;
    let wanted = checked(db, ids, true, bad)?;
    db.run(
        "DELETE FROM access_group_members WHERE group_id = ?",
        (gid,),
    )?;
    db.batch(
        "INSERT INTO access_group_members(group_id, user_id) VALUES (?, ?)",
        wanted.iter().map(|&uid| (gid, uid)).collect::<Vec<_>>(),
    )?;
    Ok(obj!(db.py(), "id"=>gid, "name"=>row.get_item("name")?, "members"=>wanted))
}

fn shared(db: &Obj<'_>, kind: &str, item: i64, bad: &Obj<'_>) -> PyResult<()> {
    let sql = match kind {
        "mcp" => "SELECT 1 FROM mcp_servers WHERE id = ? AND user_id IS NULL",
        "connection" => "SELECT 1 FROM connections WHERE id = ? AND user_id IS NULL",
        _ => return Err(pyo3::exceptions::PyKeyError::new_err(kind.to_string())),
    };
    if db.one(sql, (item,))?.is_none() {
        return reject(bad, "gone", "такого общего подключения нет", 404);
    }
    Ok(())
}

fn write_rule(
    db: &Obj<'_>,
    kind: &str,
    item: i64,
    tool: &str,
    groups: Option<&[i64]>,
) -> PyResult<()> {
    let args = (kind, item, tool);
    db.run(
        "DELETE FROM access_rules WHERE kind = ? AND item_id = ? AND tool = ?",
        args,
    )?;
    // No rule grants everyone access. An empty rule grants only administrators access.
    if let Some(groups) = groups {
        let rid = db
            .run(
                "INSERT INTO access_rules(kind, item_id, tool) VALUES (?, ?, ?)",
                args,
            )?
            .getattr("lastrowid")?
            .extract::<i64>()?;
        db.batch(
            "INSERT INTO access_rule_groups(rule_id, group_id) VALUES (?, ?)",
            groups.iter().map(|&gid| (rid, gid)).collect::<Vec<_>>(),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn access_set_rule(
    db: &Obj<'_>,
    kind: &str,
    item: i64,
    tool: &str,
    groups: Option<Vec<i64>>,
    bad: &Obj<'_>,
) -> PyResult<Option<usize>> {
    shared(db, kind, item, bad)?;
    let clean = groups.map(|ids| checked(db, ids, false, bad)).transpose()?;
    write_rule(db, kind, item, tool, clean.as_deref())?;
    Ok(clean.map(|ids| ids.len()))
}

#[pyfunction]
fn access_set_tools(
    db: &Obj<'_>,
    sid: i64,
    rules: &Bound<'_, PyDict>,
    bad: &Obj<'_>,
) -> PyResult<()> {
    shared(db, "mcp", sid, bad)?;
    let mut clean = Vec::with_capacity(rules.len());
    for (tool, groups) in rules.iter() {
        clean.push((
            tool.extract::<String>()?,
            checked(db, groups.extract()?, false, bad)?,
        ));
    }
    db.run(
        "DELETE FROM access_rules WHERE kind = 'mcp' AND item_id = ? AND tool != ''",
        (sid,),
    )?;
    for (tool, groups) in clean {
        write_rule(db, "mcp", sid, &tool, Some(&groups))?;
    }
    Ok(())
}

#[pyfunction]
fn access_name_group<'py>(
    db: &Obj<'py>,
    gid: Option<i64>,
    name: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let app = db.py().import("access")?;
    let clean = app.call_method1("_group_name", (name,))?;
    let saved = write_nested(db, || {
        access_save_group(
            db,
            gid,
            &clean,
            &app.getattr("clock")?.getattr("NOW")?,
            &app.getattr("_bad")?,
        )
    })?;
    let event = if gid.is_some() {
        "группа доступа %d переименована"
    } else {
        "группа доступа %d создана"
    };
    app.getattr("log")?
        .call_method1("info", (event, saved.as_any().get_item("id")?))?;
    Ok(saved)
}

#[pyfunction]
fn access_remove_group(db: &Obj<'_>, gid: i64) -> PyResult<()> {
    let app = db.py().import("access")?;
    write_nested(db, || access_delete_group(db, gid, &app.getattr("_bad")?))?;
    app.getattr("log")?
        .call_method1("info", ("группа доступа %d удалена", gid))?;
    Ok(())
}

#[pyfunction]
fn access_replace_members<'py>(
    db: &Obj<'py>,
    gid: i64,
    users: Vec<i64>,
) -> PyResult<Bound<'py, PyDict>> {
    let app = db.py().import("access")?;
    let saved = write_nested(db, || {
        access_set_members(db, gid, users, &app.getattr("_bad")?)
    })?;
    let total = saved.as_any().get_item("members")?.len()?;
    app.getattr("log")?
        .call_method1("info", ("группа доступа %d: участников %d", gid, total))?;
    Ok(saved)
}

#[pyfunction]
fn access_update_rule(
    db: &Obj<'_>,
    kind: &str,
    item: i64,
    tool: &str,
    groups: Option<Vec<i64>>,
) -> PyResult<()> {
    let app = db.py().import("access")?;
    let count = write_nested(db, || {
        if !app.getattr("KINDS")?.contains(kind)? {
            return Err(pyo3::exceptions::PyValueError::new_err(kind.to_owned()));
        }
        access_set_rule(db, kind, item, tool, groups, &app.getattr("_bad")?)
    })?;
    let suffix = if tool.is_empty() {
        ""
    } else {
        " (инструмент)"
    };
    let scope = count.map_or_else(|| "все".to_owned(), |n| format!("групп {n}"));
    app.getattr("log")?
        .call_method1("info", ("доступ %s %d%s: %s", kind, item, suffix, scope))?;
    Ok(())
}

#[pyfunction]
fn access_replace_tools(db: &Obj<'_>, sid: i64, rules: &Bound<'_, PyDict>) -> PyResult<()> {
    let app = db.py().import("access")?;
    write_nested(db, || {
        access_set_tools(db, sid, rules, &app.getattr("_bad")?)
    })?;
    app.getattr("log")?.call_method1(
        "info",
        ("доступ mcp %d: правил инструментов %d", sid, rules.len()),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(access_name_group, m)?)?;
    m.add_function(wrap_pyfunction!(access_remove_group, m)?)?;
    m.add_function(wrap_pyfunction!(access_replace_members, m)?)?;
    m.add_function(wrap_pyfunction!(access_update_rule, m)?)?;
    m.add_function(wrap_pyfunction!(access_replace_tools, m)?)?;
    m.add_function(wrap_pyfunction!(access_save_group, m)?)?;
    m.add_function(wrap_pyfunction!(access_delete_group, m)?)?;
    m.add_function(wrap_pyfunction!(access_set_members, m)?)?;
    m.add_function(wrap_pyfunction!(access_set_rule, m)?)?;
    m.add_function(wrap_pyfunction!(access_set_tools, m)?)?;
    Ok(())
}
