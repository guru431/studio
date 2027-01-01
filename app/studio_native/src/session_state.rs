//! Состояние сессий и одноразовые вызовы. Источник времени и случайных байтов — сервер.
use crate::{history_queries::lock_expired, http_views::static_cache};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Session<'py> = (Value<'py>, Value<'py>, bool, bool);

#[pyfunction]
pub(super) fn session_view<'py>(
    row: &Value<'py>,
    now: f64,
    renew: bool,
    renew_sec: f64,
    grace: f64,
    user: &Value<'py>,
) -> PyResult<Option<Session<'py>>> {
    if row.get_item("disabled")?.is_truthy()? || row.get_item("expires")?.le(now)? {
        return Ok(None);
    }
    let renewed = renew && now - row.get_item("renewed")?.extract::<f64>()? > renew_sec;
    let profile = user.call1((
        row.get_item("id")?,
        row.get_item("login")?,
        row.get_item("name")?,
        row.get_item("is_admin")?.is_truthy()?,
        row.get_item("theme")?,
        row.get_item("default_connection_id")?,
        row.get_item("default_model")?,
    ))?;
    Ok(Some((
        profile,
        row.get_item("csrf")?,
        renewed,
        lock_expired(row, now, grace)?,
    )))
}

#[pyfunction]
pub(super) fn login_buckets<'py>(
    py: Python<'py>,
    login: &str,
    ip: &str,
    hairpin: &str,
) -> PyResult<Bound<'py, PyList>> {
    let keys = PyList::empty(py);
    keys.append(("pair", login, ip))?;
    if ip != hairpin {
        keys.append(("ip", ip))?;
    }
    Ok(keys)
}

#[pyfunction]
pub(super) fn password_length(
    length: usize,
    minimum: usize,
    maximum: usize,
) -> Option<(&'static str, String)> {
    if length > maximum {
        Some(("long", format!("пароль длиннее {maximum} символов")))
    } else if length < minimum {
        Some(("short", format!("пароль короче {minimum} символов")))
    } else {
        None
    }
}

#[pyfunction]
pub(super) fn login_delay(fails: u64, limit: u64, cap: u64) -> u64 {
    if fails <= limit {
        0
    } else {
        (1_u64 << ((fails - limit).min(63))).min(cap)
    }
}

#[pyfunction]
pub(super) fn challenge_issue<'py>(
    records: &Dict<'py>,
    key: &Value<'py>,
    challenge: &Bound<'py, PyBytes>,
    now: &Value<'py>,
    ttl: f64,
) -> PyResult<Bound<'py, PyBytes>> {
    let stamp = now.extract::<f64>()?;
    let mut stale = Vec::new();
    for (id, item) in records {
        if stamp - item.get_item(1)?.extract::<f64>()? > ttl {
            stale.push(id);
        }
    }
    for id in stale {
        records.del_item(id)?;
    }
    records.set_item(key, (challenge, now))?;
    Ok(challenge.clone())
}

#[pyfunction]
pub(super) fn challenge_take<'py>(
    records: &Dict<'py>,
    key: &Value<'py>,
    now: f64,
    ttl: f64,
) -> PyResult<Option<Value<'py>>> {
    let Some(issued) = records.get_item(key)? else {
        return Ok(None);
    };
    records.del_item(key)?;
    if now - issued.get_item(1)?.extract::<f64>()? > ttl {
        return Ok(None);
    }
    Ok(Some(issued.get_item(0)?))
}

#[pyfunction]
pub(super) fn challenges_forget(records: &Dict<'_>, digests: &Value<'_>) -> PyResult<()> {
    for key in records.keys() {
        if digests.contains(key.get_item(0)?)? {
            records.del_item(key)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn screen_state<'py>(
    row: &Value<'py>,
    policy: &Value<'py>,
    selected: &Value<'py>,
    locked: bool,
    keys: bool,
    csrf: &Value<'py>,
    limit: i64,
) -> PyResult<Dict<'py>> {
    let fails = row.get_item("pin_fails")?.extract::<i64>()?;
    Ok(
        obj!(row.py(),"locked"=>locked,"keys"=>keys,"csrf"=>csrf,"pin"=>row.get_item("pin")?.is_truthy()?,
        "pin_left"=>limit.saturating_sub(fails).max(0),"pin_limit"=>limit,"sections"=>selected,
        "timeout"=>policy.get_item("screen_lock_timeout")?,"enabled"=>policy.get_item("screen_lock")?.is_truthy()?),
    )
}

#[pyfunction]
pub(super) fn admin_changed_fields(changes: &Dict<'_>) -> PyResult<String> {
    let mut keys = Vec::new();
    for (key, _) in changes {
        match key.extract::<&str>()? {
            "password_reset" => continue,
            "pw_hash" => keys.push("password".to_owned()),
            other => keys.push(other.to_owned()),
        }
    }
    keys.sort_unstable();
    Ok(if keys.is_empty() {
        "ничего".to_owned()
    } else {
        keys.join(", ")
    })
}

#[pyfunction]
pub(super) fn response_headers(
    headers: &Value<'_>,
    path: &str,
    shared: &Value<'_>,
    account: &Value<'_>,
    csp: &str,
    cleaner_origin: &Value<'_>,
    assets: Option<(bool, u16, String, String)>,
) -> PyResult<()> {
    headers.set_item("X-Content-Type-Options", "nosniff")?;
    headers.call_method1("setdefault", ("Referrer-Policy", "same-origin"))?;
    if matches!(path, "/share" | "/f") || path.starts_with("/share/") || path.starts_with("/f/") {
        headers.call_method1("update", (shared,))?;
    }
    if path.starts_with("/account/") {
        headers.call_method1("update", (account,))?;
    }
    if headers
        .call_method1("get", ("content-type", ""))?
        .extract::<&str>()?
        .starts_with("text/html")
    {
        let mut policy = csp.to_owned();
        if path == "/" {
            let origin = cleaner_origin.call0()?;
            if origin.is_truthy()? {
                policy.push_str("; frame-src 'self' ");
                policy.push_str(origin.extract()?);
            }
        }
        headers.call_method1("setdefault", ("Content-Security-Policy", policy))?;
    }
    if let Some((query, status, version, versioned)) =
        assets.filter(|_| path.starts_with("/static/"))
    {
        headers.set_item(
            "Cache-Control",
            static_cache(path, query, status, &version, &versioned),
        )?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_view, m)?)?;
    m.add_function(wrap_pyfunction!(login_buckets, m)?)?;
    m.add_function(wrap_pyfunction!(password_length, m)?)?;
    m.add_function(wrap_pyfunction!(login_delay, m)?)?;
    m.add_function(wrap_pyfunction!(challenge_issue, m)?)?;
    m.add_function(wrap_pyfunction!(challenge_take, m)?)?;
    m.add_function(wrap_pyfunction!(challenges_forget, m)?)?;
    m.add_function(wrap_pyfunction!(screen_state, m)?)?;
    m.add_function(wrap_pyfunction!(admin_changed_fields, m)?)?;
    m.add_function(wrap_pyfunction!(response_headers, m)?)?;
    Ok(())
}
