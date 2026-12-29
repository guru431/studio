//! Проверка и ротация копий, сверка медиатеки и сводка службы.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::account_delivery::service_summary;
use crate::backup_checks::backup_retired;
use pyo3::exceptions::PyValueError;
use pyo3::types::PySet;
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

// Один реестр полей определяет и запросы проверки, и обновления на копии.
#[pyfunction]
fn backup_catalog<'py>(registry: &Value<'py>) -> PyResult<(Tuple<'py>, Tuple<'py>)> {
    let mut reads = Vec::new();
    let mut writes = Vec::new();
    for entry in registry.try_iter()? {
        let entry = entry?;
        let mut parts = Vec::new();
        for field in entry.get_item(2)?.try_iter()? {
            let field = field?;
            let table = field.get_item(0)?;
            let column = field.get_item(1)?;
            let condition = if field.len()? > 2 && field.get_item(2)?.is_truthy()? {
                field.get_item(2)?.extract::<String>()?
            } else {
                format!("{column} IS NOT NULL")
            };
            parts.push(format!("SELECT {column} FROM {table} WHERE {condition}"));
            writes.push(format!(
                "UPDATE {table} SET {column} = rotate_fernet({column}) WHERE {condition}"
            ));
        }
        reads.push((
            entry.get_item(0)?,
            entry.get_item(1)?,
            parts.join(" UNION ALL "),
        ));
    }
    Ok((
        PyTuple::new(registry.py(), reads)?,
        PyTuple::new(registry.py(), writes)?,
    ))
}

#[pyfunction]
pub(super) fn backup_selection<'py>(
    files: &Value<'py>,
    snapshots: &Value<'py>,
    published: &Value<'py>,
    migration: &Value<'py>,
) -> PyResult<List<'py>> {
    static DAILY: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^studio-\d{8}\.db$").unwrap());
    let daily = PyList::empty(files.py());
    let migrations = PyList::empty(files.py());
    for path in files.try_iter()? {
        let path = path?;
        if path
            .getattr("name")?
            .extract::<&str>()
            .is_ok_and(|s| DAILY.is_match(s))
        {
            daily.append(path)?;
        }
    }
    for path in snapshots.try_iter()? {
        let path = path?;
        let hit = migration.call_method1("fullmatch", (path.getattr("name")?,))?;
        if !hit.is_none() {
            migrations.append((hit.get_item(1)?, path))?;
        }
    }
    backup_retired(&daily, &migrations, published)
}

#[pyfunction]
fn backup_listing<'py>(
    entries: &Value<'py>,
    pattern: &str,
) -> PyResult<(usize, Option<Value<'py>>)> {
    let matches = entries.py().import("fnmatch")?.getattr("fnmatchcase")?;
    let mut count = 0;
    let mut last: Option<Value<'py>> = None;
    for entry in entries.try_iter()? {
        let name = entry?.getattr("name")?;
        if matches.call1((&name, pattern))?.is_truthy()? {
            count += 1;
            if last.is_none() || name.gt(last.as_ref())? {
                last = Some(name);
            }
        }
    }
    Ok((count, last))
}

#[pyfunction]
pub(super) fn backup_complete(out: &Dict<'_>, elapsed: &Value<'_>) -> PyResult<()> {
    let ok = !out.as_any().get_item("problems")?.is_truthy()?
        && !out.as_any().get_item("skipped")?.is_truthy()?;
    out.set_item("ok", ok)?;
    out.set_item("took", elapsed.call_method1("__round__", (1,))?)
}

#[pyfunction]
pub(super) fn backup_status(out: &Value<'_>) -> PyResult<u8> {
    Ok(
        if out.get_item("ok")?.is_truthy()? || out.get_item("skipped")?.is_truthy()? {
            0
        } else if out.get_item("backup")?.is_none() {
            2
        } else {
            1
        },
    )
}

#[pyfunction]
pub(super) fn backup_media<'py>(rows: &Value<'py>) -> PyResult<Bound<'py, PySet>> {
    let mut expected = HashSet::new();
    for row in rows.try_iter()? {
        let row = row?;
        let owner = format!("u{}", row.get_item(0)?);
        let id = row.get_item(1)?;
        let mid = id.extract::<&str>()?;
        let path = row.get_item(2)?;
        let relative = path.extract::<&str>()?;
        let mut parts = relative
            .split('/')
            .filter(|s| !matches!(*s, "" | "."))
            .collect::<Vec<_>>();
        if relative.starts_with('/')
            || parts.first().copied() != Some(owner.as_str())
            || parts.contains(&"..")
            || mid.len() != 32
            || !mid
                .bytes()
                .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
        {
            return Err(PyValueError::new_err("invalid media path"));
        }
        expected.insert(parts.join("/"));
        if row.get_item(3)?.is_truthy()? {
            parts.pop();
            let name = crate::media_stream::thumbnail_name(mid);
            parts.push(&name);
            expected.insert(parts.join("/"));
        }
    }
    PySet::new(rows.py(), expected)
}

#[pyfunction]
pub(super) fn service_counters(now: f64) -> (&'static str, (f64, f64, f64)) {
    (
        "SELECT (SELECT count(*) FROM cleaner_deletions) AS total, (SELECT min(queued) FROM cleaner_deletions) AS oldest, \
        (SELECT count(*) FROM project_members WHERE expires > ?1 AND expires <= ?2) + \
        (SELECT count(*) FROM chat_project_members WHERE expires > ?1 AND expires <= ?2) AS expiring, \
        COALESCE(SUM(CASE WHEN kind = 'login_fail' THEN count ELSE 0 END), 0) AS login, \
        COALESCE(SUM(CASE WHEN kind = 'unlock_fail' AND detail = 'pin' THEN count ELSE 0 END), 0) AS pin, \
        COALESCE(SUM(CASE WHEN kind = 'login_fail' AND u.ldap_guid IS NOT NULL THEN count ELSE 0 END), 0) AS ldap \
        FROM security_events e JOIN users u ON u.id = e.user_id \
        WHERE e.created >= ?3 AND kind IN ('login_fail', 'unlock_fail')",
        (now, now + 86400.0, now - 3600.0),
    )
}

#[pyfunction]
pub(super) fn service_dashboard<'py>(
    storage: &Value<'py>,
    worker: &Value<'py>,
    cli: (Value<'py>, Value<'py>),
    row: &Value<'py>,
    rehearsal: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let cleaner = obj!(py,"total"=>row.get_item("total")?,"oldest"=>row.get_item("oldest")?);
    let failures = obj!(py,"login"=>row.get_item("login")?,"pin"=>row.get_item("pin")?,"ldap"=>row.get_item("ldap")?);
    service_summary(
        storage,
        worker,
        cli,
        &cleaner,
        &row.get_item("expiring")?,
        &failures,
        rehearsal,
    )
}

#[pyfunction]
pub(super) fn admin_effects(
    was: &Value<'_>,
    body: &Value<'_>,
) -> PyResult<(bool, bool, Option<&'static str>)> {
    let password = !body.getattr("password")?.is_none();
    if password && !was.is_none() && !was.get_item("ldap_guid")?.is_none() {
        return Err(PyValueError::new_err("ldap_password"));
    }
    let admin = body.getattr("is_admin")?;
    let disabled = body.getattr("disabled")?.is_truthy()?;
    let event = if !was.is_none()
        && !admin.is_none()
        && was.get_item("is_admin")?.is_truthy()? != admin.is_truthy()?
    {
        Some(if admin.is_truthy()? {
            "admin_grant"
        } else {
            "admin_revoke"
        })
    } else {
        None
    };
    Ok((
        disabled || (!admin.is_none() && !admin.is_truthy()?),
        disabled || password,
        event,
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(backup_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(backup_selection, m)?)?;
    m.add_function(wrap_pyfunction!(backup_listing, m)?)?;
    m.add_function(wrap_pyfunction!(backup_complete, m)?)?;
    m.add_function(wrap_pyfunction!(backup_status, m)?)?;
    m.add_function(wrap_pyfunction!(backup_media, m)?)?;
    m.add_function(wrap_pyfunction!(service_counters, m)?)?;
    m.add_function(wrap_pyfunction!(service_dashboard, m)?)?;
    m.add_function(wrap_pyfunction!(admin_effects, m)?)?;
    Ok(())
}
