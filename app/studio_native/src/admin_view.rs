//! Панель администратора. Доступ, секреты и обращения к хранилищу остаются в Python.
use crate::gallery::fields;
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn user<'py>(row: &Value<'py>, loads: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let groups = loads.call1((row.get_item("access_groups")?,))?;
    let ids = PyList::empty(py);
    let names = PyList::empty(py);
    for pair in groups.try_iter()? {
        let pair = pair?;
        ids.append(pair.get_item(0)?)?;
        names.append(pair.get_item(1)?)?;
    }
    Ok(
        obj!(py, "id"=>row.get_item("id")?, "login"=>row.get_item("login")?, "name"=>row.get_item("name")?,
        "is_admin"=>row.get_item("is_admin")?.is_truthy()?, "email"=>row.get_item("email")?,
        "disabled"=>row.get_item("disabled")?.is_truthy()?, "created"=>row.get_item("created")?,
        "connections"=>row.get_item("connections")?, "ldap"=>!row.get_item("ldap_guid")?.is_none(),
        "groups"=>ids, "group_names"=>names),
    )
}

#[pyfunction]
pub fn admin_user<'py>(row: &Value<'py>) -> PyResult<Dict<'py>> {
    user(row, &row.py().import("json")?.getattr("loads")?)
}

#[pyfunction]
pub fn admin_users<'py>(
    rows: &Value<'py>,
    busy: &Value<'py>,
    present: &Value<'py>,
    now: f64,
    recent_sec: f64,
    oidc: bool,
) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let loads = py.import("json")?.getattr("loads")?;
    let items = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let item = user(&row, &loads)?;
        let uid = row.get_item("id")?;
        let last = row.get_item("last_activity")?;
        let active = !row.get_item("disabled")?.is_truthy()?;
        let recent = active && !last.is_none() && now - last.extract::<f64>()? < recent_sec;
        let status = if active && busy.contains(&uid)? {
            "working"
        } else if recent {
            "recent"
        } else {
            "inactive"
        };
        item.set_item("activity", status)?;
        item.set_item("last_activity", last)?;
        item.set_item("online", active && present.contains(&uid)?)?;
        item.set_item("recently_active", recent)?;
        if oidc {
            item.set_item(
                "cleaner_oidc_subject",
                row.get_item("cleaner_oidc_subject")?,
            )?;
        }
        items.append(item)?;
    }
    Ok(items)
}

#[pyfunction]
pub fn admin_patch<'py>(
    py: Python<'py>,
    login: Option<&str>,
    name: Option<&str>,
    is_admin: Option<bool>,
    disabled: Option<bool>,
    pattern: &str,
) -> PyResult<Dict<'py>> {
    let changes = PyDict::new(py);
    if let Some(login) = login {
        let login = trim(login).to_lowercase();
        if py
            .import("re")?
            .call_method1("fullmatch", (pattern, &login))?
            .is_none()
        {
            return Err(PyValueError::new_err("login"));
        }
        changes.set_item("login", login)?;
    }
    if let Some(name) = name {
        let name = trim(name);
        if name.is_empty() {
            return Err(PyValueError::new_err("name"));
        }
        changes.set_item("name", name)?;
    }
    for (field, flag) in [("is_admin", is_admin), ("disabled", disabled)] {
        if let Some(flag) = flag {
            changes.set_item(field, u8::from(flag))?;
        }
    }
    Ok(changes)
}

#[pyfunction]
pub fn admin_storage<'py>(
    waiting: &Value<'py>,
    orphans: &Value<'py>,
    last: &Value<'py>,
    copy: &Value<'py>,
    stale_sec: i64,
    now: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = waiting.py();
    let pending = obj!(py, "files"=>waiting.get_item(0)?, "since"=>waiting.get_item(1)?);
    let check = if last.is_none() {
        None
    } else {
        let check = fields(last, &["ok", "problems", "at", "backup_at"])?;
        check.set_item(
            "skipped",
            last.call_method1("get", ("skipped",))?.is_truthy()?,
        )?;
        check.set_item("age", now.sub(last.get_item("at")?)?)?;
        Some(check)
    };
    let copy = if copy.is_truthy()? {
        Some(fields(copy, &["ok", "at"])?)
    } else {
        None
    };
    Ok(
        obj!(py, "pending"=>pending, "orphans"=>orphans, "check"=>check, "copy"=>copy, "stale_sec"=>stale_sec),
    )
}

#[pyfunction]
pub fn admin_share<'py>(state: &str, probe: &Value<'py>, now: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = probe.py();
    let share = obj!(py, "state"=>state);
    let backup = obj!(py, "state"=>"unknown");
    if state == "ok" {
        share.set_item("free", probe.get_item(0)?)?;
        share.set_item("total", probe.get_item(1)?)?;
        let copies = probe.get_item(2)?;
        if copies.is_truthy()? {
            let newest = probe.get_item(3)?;
            backup.set_item("state", "ok")?;
            backup.set_item("copies", copies)?;
            backup.set_item("at", &newest)?;
            backup.set_item("age", now.sub(newest)?)?;
        } else if copies.eq(0)? {
            backup.set_item("state", "none")?;
        }
    } else {
        share.set_item(
            "message",
            if state == "stalled" {
                "хранилище не отвечает"
            } else {
                "хранилище недоступно"
            },
        )?;
    }
    Ok(obj!(py, "share"=>share, "backup"=>backup))
}

#[pyfunction]
pub fn admin_allowlist<'py>(parsed: &Value<'py>, supplied: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = parsed.py();
    let seen = PyDict::new(py);
    let comments = PyDict::new(py);
    for pair in parsed.try_iter()? {
        let pair = pair?;
        let entry = pair.get_item(1)?;
        if seen.contains(&entry)? {
            continue;
        }
        seen.set_item(&entry, py.None())?;
        let comment = supplied
            .get_item(&entry)?
            .or(supplied.get_item(pair.get_item(0)?)?);
        if let Some(comment) = comment {
            if comment.is_truthy()? {
                comments.set_item(entry, comment)?;
            }
        }
    }
    Ok(obj!(py,"entries"=>seen.keys(),"comments"=>comments))
}

#[pyfunction]
pub fn admin_policy<'py>(rules: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = rules.py();
    let tools = PyDict::new(py);
    let names = rules.keys();
    names.sort()?;
    for tool in names.iter() {
        let rule = rules.as_any().get_item(&tool)?;
        let world = rule.get_item("open_world")?;
        let confirm = rule.get_item("confirm")?;
        let confirm = if confirm.is_none() {
            None
        } else if confirm.eq("never")? {
            Some("never")
        } else {
            Some("always")
        };
        tools.set_item(tool,obj!(py, "open_world"=>(!world.is_none()).then_some(world.is_truthy()?), "confirm"=>confirm))?;
    }
    Ok(obj!(py,"tools"=>tools))
}

#[pyfunction]
pub fn admin_policy_rows<'py>(sid: i64, rules: &Dict<'py>) -> PyResult<Bound<'py, PyList>> {
    let rows = PyList::empty(rules.py());
    for (tool, rule) in rules.iter() {
        let world = rule.getattr("open_world")?.extract::<Option<bool>>()?;
        let confirm = rule.getattr("confirm")?;
        if world.is_some() || !confirm.is_none() {
            let value = if confirm.eq("never")? {
                Some("never")
            } else if confirm.eq("always")? {
                Some("true")
            } else {
                None
            };
            rows.append((sid, tool, world.map(u8::from), value))?;
        }
    }
    Ok(rows)
}
