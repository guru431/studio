//! Список проектов, статистика Git и сведения об обновлении моста.
use crate::computers::{allowed, flag, number, text};
use crate::events::{chat_id, project_id};
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};
use std::collections::HashSet;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn event_time<'py>(v: &Value<'py>) -> Option<Value<'py>> {
    ((v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>())
        && v.extract::<f64>().is_ok_and(f64::is_finite))
    .then(|| v.clone())
}

pub(super) fn count<'py>(data: &Value<'py>, key: &str) -> Option<Value<'py>> {
    at(data, &[key]).filter(|v| v.is_exact_instance_of::<PyInt>() && v.ge(0).unwrap_or(false))
}

fn code_size<'py>(data: &Value<'py>, key: &str) -> Option<Value<'py>> {
    at(data, &["code_size_version"]).filter(|v| v.eq(3).unwrap_or(false))?;
    count(data, key)
}

#[pyfunction]
pub fn agent_projects<'py>(
    raw: &Value<'py>,
    owner: bool,
    android: bool,
    mirrors: &Dict<'py>,
    shared: &Dict<'py>,
    grants: &Dict<'py>,
    path_max: usize,
) -> PyResult<Dict<'py>> {
    let py = raw.py();
    let out = PyList::empty(py);
    for row in items(Some(raw.clone())) {
        let Some(pid) = text(&row, "pid").filter(|s| project_id(s)) else {
            continue;
        };
        let Some(name) = at(&row, &["name"]).filter(|v| v.is_instance_of::<PyString>()) else {
            continue;
        };
        let members = shared.get_item(&pid)?;
        let item = obj!(py, "pid" => &pid, "name" => name, "shared" => members.is_some());
        if let Some(n) = members.filter(|_| owner) {
            item.set_item("member_count", n)?;
        }
        if let Some(n) = mirrors
            .get_item(&pid)?
            .filter(|v| v.is_truthy().unwrap_or(false))
        {
            item.set_item("mirror_count", n)?;
        }
        if let Some(grant) = grants.get_item(&pid)? {
            item.set_item("readonly", grant.get_item("role")?.eq("viewer")?)?;
            item.set_item("expires", grant.get_item("expires")?)?;
        }
        if android {
            item.set_item("virtual", flag(&row, "virtual"))?;
            item.set_item(
                "available",
                !matches!(
                    at(&row, &["available"]).and_then(|v| v.extract::<bool>().ok()),
                    Some(false)
                ),
            )?;
            item.set_item("upload", flag(&row, "upload"))?;
            if flag(&row, "upload") && flag(&row, "edit") && !flag(&row, "virtual") {
                item.set_item("edit", true)?;
            }
        } else if owner {
            if let Some(dir) = text(&row, "dir").filter(|s| {
                !s.is_empty()
                    && s.chars().count() <= path_max
                    && !s.chars().any(|c| c.is_ascii_control())
            }) {
                item.set_item("dir", dir)?;
            }
        }
        if let Some(size) = code_size(&row, "last_code_bytes") {
            item.set_item("last_code_bytes", size)?;
        }
        out.append(item)?;
    }
    Ok(obj!(py, "items" => out))
}

fn remote<'py>(v: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    if !v.is_instance_of::<PyDict>() {
        return Ok(None);
    }
    let behind = count(v, "behind");
    let ahead = count(v, "ahead");
    let positive = |n: &Option<Value<'_>>| n.as_ref().is_some_and(|v| v.gt(0).unwrap_or(false));
    let state = if text(v, "state").as_deref() == Some("missing") {
        "missing"
    } else if behind.is_some() && ahead.is_some() {
        match (positive(&behind), positive(&ahead)) {
            (true, true) => "diverged",
            (true, false) => "behind",
            (false, true) => "ahead",
            (false, false) => "current",
        }
    } else {
        "unknown"
    };
    if state == "missing" || state == "unknown" || !crate::schema::is(v, &["state"], state) {
        return Ok(Some(
            obj!(v.py(), "state" => if state=="missing"{"missing" } else { "unknown" },
                "behind" => v.py().None(), "ahead" => v.py().None()),
        ));
    }
    Ok(Some(
        obj!(v.py(), "state" => state, "behind" => behind, "ahead" => ahead),
    ))
}

#[pyfunction]
pub fn project_status<'py>(data: &Value<'py>, size: bool) -> PyResult<Dict<'py>> {
    let py = data.py();
    let out = PyDict::new(py);
    for key in ["findings", "ideas", "changed", "unpushed"] {
        out.set_item(key, count(data, key))?;
    }
    if size {
        out.set_item("code_bytes", code_size(data, "code_bytes"))?;
    }
    if let Some(github) = at(data, &["github"]) {
        out.set_item("github", remote(&github)?)?;
    }
    if let Some(raw) = at(data, &["remotes"]) {
        let mut seen = HashSet::new();
        let remotes = PyList::empty(py);
        for row in items(Some(raw)).take(64) {
            let Some(name) = text(&row, "name").filter(|s| {
                !s.is_empty()
                    && s.chars().count() <= 128
                    && !s.chars().any(|c| c.is_ascii_control())
            }) else {
                continue;
            };
            if !seen.insert(name.clone()) {
                continue;
            }
            if let Some(status) = remote(&row)? {
                status.set_item("name", name)?;
                remotes.append(status)?;
            }
        }
        out.set_item("remotes", remotes)?;
    }
    if flag(data, "github_pending") {
        out.set_item("github_pending", true)?;
    }
    for key in ["modified", "checked_at", "github_checked_at"] {
        let raw = at(data, &[key]);
        if key != "github_checked_at" || raw.is_some() {
            out.set_item(key, raw.as_ref().and_then(event_time))?;
        }
    }
    out.set_item(
        "git",
        allowed(data, "git", &["ok", "not_git", "error"])
            .as_deref()
            .unwrap_or("error"),
    )?;
    Ok(out)
}

#[pyfunction]
pub fn project_last<'py>(listing: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(listing.py());
    let Some(rows) = at(listing, &["items"]).and_then(|v| v.cast_into::<PyList>().ok()) else {
        return Ok(out);
    };
    let mut latest: Option<Value<'py>> = None;
    for row in rows {
        if !at(&row, &["chat"]).is_some_and(|chat| chat_id(&chat)) {
            continue;
        }
        if let Some(t) = at(&row, &["modified"]).as_ref().and_then(event_time) {
            if latest.as_ref().is_none_or(|v| t.gt(v).unwrap_or(false)) {
                latest = Some(t);
            }
        }
    }
    if latest.is_some()
        || at(listing, &["complete"]).and_then(|v| v.extract::<bool>().ok()) != Some(false)
    {
        out.set_item("last_message", latest)?;
    }
    Ok(out)
}

/// Стадия обновления; `holds` (мост ≥ 0.20.0, только в `waiting`) — что держит ожидание: числа и признак;
/// `message` (мост ≥ 0.42.0, только в `failed`) — слова моста об итоге прошлого перехода (откат, неподтверждённый
/// запуск, прежний мост не вышел).
#[pyfunction]
pub fn update_status<'py>(data: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let stage = allowed(
        data,
        "state",
        &["idle", "preparing", "waiting", "restarting", "failed"],
    )
    .unwrap_or_else(|| "failed".into());
    let out = obj!(py, "state" => &stage,
        "version" => at(data, &["version"]).filter(|v|v.is_instance_of::<PyString>()));
    if stage == "failed" {
        if let Some(message) = at(data, &["message"]).filter(|v| {
            v.is_instance_of::<PyString>() && v.len().is_ok_and(|n| (1..=300).contains(&n))
        }) {
            out.set_item("message", message)?;
        }
    } else if stage == "waiting" {
        if let Some(holds) = at(data, &["holds"]) {
            let counts = PyDict::new(py);
            for k in ["tasks", "asking", "requests"] {
                let Some(n) = number(&holds, k).filter(|n| *n <= 10000) else {
                    return Ok(out);
                };
                counts.set_item(k, n)?;
            }
            if let Some(desktop) =
                at(&holds, &["desktop"]).filter(|v| v.is_exact_instance_of::<PyBool>())
            {
                counts.set_item("desktop", desktop)?;
                out.set_item("holds", counts)?;
            }
        }
    }
    Ok(out)
}
