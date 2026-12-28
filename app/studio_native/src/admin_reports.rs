//! Reports for the local administrator and the current account.
use crate::account_actions::admin_present_users;
use crate::account_view::account_events;
use crate::admin_view::{admin_user, admin_users};
use crate::maintenance::{service_counters, service_dashboard};
use crate::notification_store::notify_backup;
use crate::record_access::event_page;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
use std::collections::HashSet;

#[pyfunction]
fn admin_record<'py>(
    db: &Obj<'py>,
    sql: &str,
    uid: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let row = db.one(&format!("{sql} WHERE u.id = ?"), (uid,))?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some(admin_user(&row)?))
}

#[pyfunction]
fn admin_directory<'py>(
    db: &Obj<'py>,
    sql: &str,
    busy: &Obj<'py>,
    now: f64,
    presence: f64,
    recent: f64,
    oidc: bool,
) -> PyResult<Bound<'py, PyList>> {
    let present = PySet::empty(db.py())?;
    for row in admin_present_users(db, now, now - presence)?.try_iter()? {
        present.add(row?.get_item(0)?)?;
    }
    let users = db.run(&format!("{sql} ORDER BY u.id"), ())?;
    admin_users(&users, busy, &present, now, recent, oidc)
}

#[pyfunction]
fn admin_dashboard<'py>(
    db: &Obj<'py>,
    now: f64,
    storage: &Obj<'py>,
    worker: &Obj<'py>,
    cli: (Obj<'py>, Obj<'py>),
    rehearsal: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (sql, args) = service_counters(now);
    let counters = db.one(sql, args)?;
    service_dashboard(storage, worker, cli, &counters, &rehearsal.call1((db,))?)
}

#[pyfunction]
fn admin_backup_notices<'py>(
    db: &Obj<'py>,
    checks: &Obj<'py>,
    now: &Obj<'py>,
    stale: Option<f64>,
    notify: &Obj<'py>,
    title: &Obj<'py>,
    warning: &Obj<'py>,
) -> PyResult<usize> {
    let mut notified = HashSet::new();
    let kwargs = obj!(db.py(),"title"=>title);
    for check in checks.try_iter()? {
        let (key, tag, templates): (String, String, Bound<'py, PyDict>) = check?.extract()?;
        let Some((admins, count)) = notify_backup(db, &key, now, stale)? else {
            continue;
        };
        let messages = if tag == "backup-check" {
            let result = PyDict::new(db.py());
            for (lang, template) in templates.iter() {
                result.set_item(lang, template.call_method1("format", (&count,))?)?;
            }
            result
        } else {
            templates
        };
        for uid in &admins {
            notify.call((*uid, &messages, "admin", &tag), Some(&kwargs))?;
            notified.insert(*uid);
        }
        warning.call1(("%s: уведомлены администраторы (%d)", tag, admins.len()))?;
    }
    Ok(notified.len())
}

#[pyfunction]
fn account_event_list<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    current: &Obj<'py>,
    before: &Obj<'py>,
    limit: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let size = limit.into_pyobject(db.py())?;
    let (sql, args) = event_page(uid, &size, before, None)?;
    let rows = db.all(&sql, args)?;
    account_events(rows.cast()?, current, limit)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(admin_record, m)?)?;
    m.add_function(wrap_pyfunction!(admin_directory, m)?)?;
    m.add_function(wrap_pyfunction!(admin_dashboard, m)?)?;
    m.add_function(wrap_pyfunction!(admin_backup_notices, m)?)?;
    m.add_function(wrap_pyfunction!(account_event_list, m)?)?;
    Ok(())
}
