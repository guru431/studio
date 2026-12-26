//! Профиль и карточки владельца. Секреты и проверка прав остаются на сервере.
use crate::gallery::fields;
use crate::schema::at;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::collections::BTreeSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn flags(row: &Value<'_>, out: &Dict<'_>, keys: &[&str]) -> PyResult<()> {
    for &key in keys {
        out.set_item(key, row.get_item(key)?.is_truthy()?)?;
    }
    Ok(())
}

#[pyfunction]
pub fn account_profile<'py>(
    row: &Value<'py>,
    accents: &Value<'py>,
    managed_https: bool,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let out = fields(
        row,
        &[
            "id",
            "login",
            "name",
            "email",
            "theme",
            "timezone",
            "screen_lock_timeout",
            "computer_pin_timeout",
            "password_reset",
        ],
    )?;
    flags(
        row,
        &out,
        &[
            "is_admin",
            "email_codes",
            "login_notice",
            "screen_lock",
            "exa_key",
            "pin",
            "ldap",
            "memory_on",
        ],
    )?;
    out.set_item(
        "managed_https",
        managed_https && row.get_item("is_admin")?.is_truthy()?,
    )?;
    let loads = py.import("json")?.getattr("loads")?;
    let views = loads.call1((row.get_item("views")?,))?;
    let accent = views.call_method1("pop", ("accent", py.None()))?;
    out.set_item(
        "accent",
        if accents.contains(&accent)? {
            accent
        } else {
            accents.get_item(0)?
        },
    )?;
    out.set_item(
        "model_source_order",
        views.call_method1("pop", ("model_source_order", PyList::empty(py)))?,
    )?;
    out.set_item("views", views)?;
    for key in ["code_defaults", "screen_lock_sections"] {
        out.set_item(key, loads.call1((row.get_item(key)?,))?)?;
    }
    Ok(out)
}

fn settings<'py>(stored: &Value<'py>) -> PyResult<Dict<'py>> {
    Ok(stored
        .py()
        .import("json")?
        .call_method1("loads", (stored,))?
        .cast_into::<PyDict>()?)
}

#[pyfunction]
pub fn profile_views<'py>(
    stored: &Value<'py>,
    changes: &Dict<'py>,
    order: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let views = settings(stored)?;
    views.update(changes.as_mapping())?;
    if !order.is_none() {
        let keys = PyDict::new(stored.py());
        for key in order.try_iter()? {
            keys.set_item(key?, stored.py().None())?;
        }
        views.set_item("model_source_order", keys.keys())?;
    }
    Ok(views)
}

#[pyfunction]
pub fn profile_defaults<'py>(
    stored: &Value<'py>,
    choices: &Dict<'py>,
    engines: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let out = settings(stored)?;
    for (engine, choice) in choices {
        if let Some(old) = out.get_item(&engine)? {
            old.cast::<PyDict>()?
                .update(choice.cast::<PyDict>()?.as_mapping())?;
        } else {
            out.set_item(engine, choice.cast::<PyDict>()?.copy()?)?;
        }
    }
    // У старых профилей приоритет есть только у первых трёх агентов.
    let ranks = PySet::empty(out.py())?;
    let mut count = 0;
    let mut missing = false;
    for (i, engine) in engines.try_iter()?.enumerate() {
        let priority = out.get_item(engine?)?.and_then(|v| at(&v, &["priority"]));
        if let Some(value) = priority.filter(|v| !v.is_none()) {
            ranks.add(value)?;
            count += 1;
        } else if i < 3 {
            missing = true;
        }
    }
    if count > 0 && (missing || ranks.len() != count) {
        return Ok(None);
    }
    for i in 1..=count {
        if !ranks.contains(i)? {
            return Ok(None);
        }
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn account_sessions<'py>(rows: &List<'py>) -> PyResult<Vec<Dict<'py>>> {
    let mut items = Vec::with_capacity(rows.len());
    for row in rows {
        let out = fields(
            &row,
            &[
                "id", "current", "created", "active", "browser", "os", "model", "label", "ip",
            ],
        )?;
        flags(&row, &out, &["push", "ntfy"])?;
        let device = row.get_item("device")?;
        if device.is_truthy()? {
            out.set_item("device", device)?;
        } else {
            out.set_item(
                "device",
                row.get_item("mobile")?.is_truthy()?.then_some("phone"),
            )?;
        }
        let active = row
            .get_item("active")?
            .extract::<Option<f64>>()?
            .unwrap_or_default();
        items.push((row.get_item("current")?.is_truthy()?, active, out));
    }
    items.sort_by(|a, b| {
        b.0.cmp(&a.0)
            .then_with(|| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal))
    });
    Ok(items.into_iter().map(|(_, _, item)| item).collect())
}

#[pyfunction]
pub fn account_project_names<'py>(items: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(items.py());
    for item in items.try_iter()? {
        let item = item?;
        if let (Some(pid), Some(name)) = (at(&item, &["pid"]), at(&item, &["name"])) {
            if pid.is_instance_of::<PyString>() && name.is_instance_of::<PyString>() {
                out.set_item(pid, name)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn account_computers(members: &List<'_>, shares: &List<'_>) -> PyResult<Vec<i64>> {
    let mut ids = BTreeSet::new();
    for r in members.iter().chain(shares.iter()) {
        if let Some(id) = r.get_item("agent_id")?.extract::<Option<i64>>()? {
            ids.insert(id);
        }
    }
    Ok(ids.into_iter().collect())
}

fn place(row: &Value<'_>, out: &Dict<'_>, names: &Dict<'_>) -> PyResult<()> {
    let known = names.get_item(row.get_item("agent_id")?)?;
    if let Some(known) = known.filter(|v| !v.is_none()) {
        let name = known.cast::<PyDict>()?.get_item(row.get_item("project")?)?;
        out.set_item("missing", name.is_none())?;
        out.set_item("name", name)?;
    } else {
        out.set_item("missing", out.py().None())?;
        out.set_item("name", out.py().None())?;
    }
    Ok(())
}

#[pyfunction]
pub fn account_access<'py>(
    members: &List<'py>,
    chat_members: &List<'py>,
    shares: &List<'py>,
    names: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = members.py();
    let out = PyDict::new(py);
    for (key, rows) in [("members", members), ("chat_members", chat_members)] {
        let list = PyList::empty(py);
        for row in rows {
            let item = fields(&row, &["project", "user_id", "login", "role", "expires"])?;
            flags(&row, &item, &["disabled"])?;
            if key == "members" {
                item.set_item("computer_id", row.get_item("agent_id")?)?;
                item.set_item("computer", row.get_item("computer")?)?;
                item.set_item("created", row.get_item("created")?)?;
                place(&row, &item, names)?;
            } else {
                item.set_item("name", row.get_item("name")?)?;
            }
            list.append(item)?;
        }
        out.set_item(key, list)?;
    }
    let list = PyList::empty(py);
    for row in shares {
        let item = fields(
            &row,
            &[
                "id",
                "title",
                "item_id",
                "item_kind",
                "chat_id",
                "session_id",
                "computer",
                "project",
                "created",
                "expires",
                "views",
                "viewed",
                "fails",
            ],
        )?;
        flags(&row, &item, &["trashed", "protected"])?;
        let agent = row.get_item("agent_id")?;
        let section = row.get_item("section")?;
        if section.is_truthy()? {
            item.set_item("kind", section)?;
        } else {
            item.set_item("kind", if agent.is_truthy()? { "code" } else { "chat" })?;
        }
        if agent.is_truthy()? {
            place(&row, &item, names)?;
        }
        item.set_item("computer_id", agent)?;
        list.append(item)?;
    }
    out.set_item("shares", list)?;
    Ok(out)
}

#[pyfunction]
pub fn account_events<'py>(
    rows: &List<'py>,
    current: &Value<'py>,
    page: usize,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    let items = PyList::empty(rows.py());
    for row in rows {
        let item = fields(
            &row,
            &[
                "id", "created", "kind", "detail", "device", "session", "ip", "count", "first",
            ],
        )?;
        item.set_item("current", row.get_item("session")?.eq(current)?)?;
        items.append(item)?;
    }
    if rows.len() == page {
        out.set_item("next", rows.as_any().get_item(-1)?.get_item("id")?)?;
    } else {
        out.set_item("next", rows.py().None())?;
    }
    out.set_item("items", items)?;
    Ok(out)
}
