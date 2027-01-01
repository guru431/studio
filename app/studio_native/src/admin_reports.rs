//! Reports for the local administrator and the current account.
use crate::account_actions::admin_present_users;
use crate::account_view::account_events;
use crate::admin_view::{admin_share, admin_user, admin_users};
use crate::maintenance::{service_counters, service_dashboard};
use crate::notification_store::notify_backup;
use crate::record_access::event_page;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::{PyException, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
use std::collections::HashSet;

const USERS_SQL: &str = "SELECT u.id, u.login, u.name, u.is_admin, u.disabled, u.created, u.email, u.ldap_guid, u.last_activity, \
    (SELECT subject FROM cleaner_oidc_subjects WHERE user_id = u.id) AS cleaner_oidc_subject, \
    (SELECT COUNT(*) FROM connections c WHERE c.user_id = u.id) AS connections, \
    (SELECT json_group_array(json_array(id, name)) FROM (SELECT g.id, g.name FROM access_group_members m \
    JOIN access_groups g ON g.id = m.group_id WHERE m.user_id = u.id ORDER BY g.id)) AS access_groups FROM users u";

#[pyfunction]
pub(super) fn admin_record<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let row = db.one(&format!("{USERS_SQL} WHERE u.id = ?"), (uid,))?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some(admin_user(&row)?))
}

#[pyfunction]
pub(super) fn admin_directory<'py>(
    db: &Obj<'py>,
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
    let users = db.run(&format!("{USERS_SQL} ORDER BY u.id"), ())?;
    admin_users(&users, busy, &present, now, recent, oidc)
}

#[pyfunction]
pub(super) fn admin_connection_list<'py>(
    connections: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = connections.py();
    let items = PyList::empty(py);
    let options = obj!(py,"passport"=>false);
    for row in connections.call_method1("list_for", (uid,))?.try_iter()? {
        items.append(connections.call_method("out", (row?,), Some(&options))?)?;
    }
    Ok(obj!(py,"items"=>items))
}

#[pyfunction]
pub(super) fn admin_connection_view<'py>(
    card: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    let result = card.copy()?;
    result.call_method1("pop", ("passport", card.py().None()))?;
    Ok(result)
}

#[pyfunction]
fn consume_probe_failure(future: &Obj<'_>) -> PyResult<()> {
    if !future.call_method0("cancelled")?.is_truthy()? {
        future.call_method0("exception")?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn admin_probe_result<'py>(
    probe: &Obj<'py>,
    done: bool,
    timeout: &Obj<'py>,
    now: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = probe.py();
    let none = py.None().into_bound(py);
    if !done {
        // Асинхронно забираем отказ: текст позднего исключения может содержать путь.
        probe.call_method1(
            "add_done_callback",
            (wrap_pyfunction!(consume_probe_failure, py)?,),
        )?;
        log.call_method1("warning", ("хранилище: проба не ответила за %s с", timeout))?;
        return admin_share("stalled", &none, &none);
    }
    match probe.call_method0("result") {
        Ok(found) => admin_share("ok", &found, &now.call0()?),
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            log.call_method1(
                "warning",
                ("хранилище: недоступно (%s)", e.get_type(py).name()?),
            )?;
            admin_share("down", &none, &none)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn admin_verify_backup<'py>(
    verify: &Obj<'py>,
    failed: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = verify.py();
    match verify.call0() {
        Ok(result) => {
            let status = if result.get_item("ok")?.is_truthy()? {
                "ok"
            } else {
                "fail"
            };
            log.call_method1("info", ("backup-check: %s", status))?;
            Ok(result)
        }
        Err(e) if e.is_instance_of::<PyException>(py) => {
            log.call_method1(
                "warning",
                ("backup-check: fail (%s)", e.get_type(py).name()?),
            )?;
            Ok(failed.clone())
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn admin_backup_state<'py>(current: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let py = current.py();
    if current.is_none() {
        return Ok(obj!(py,"state"=>"idle"));
    }
    if !current.call_method0("done")?.is_truthy()? {
        return Ok(obj!(py,"state"=>"running"));
    }
    Ok(obj!(py,"state"=>"done","result"=>current.call_method0("result")?))
}

#[pyfunction]
pub(super) fn admin_dashboard<'py>(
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
pub(super) fn account_event_list<'py>(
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
    m.add_function(wrap_pyfunction!(admin_connection_list, m)?)?;
    m.add_function(wrap_pyfunction!(admin_connection_view, m)?)?;
    m.add_function(wrap_pyfunction!(admin_probe_result, m)?)?;
    m.add_function(wrap_pyfunction!(admin_verify_backup, m)?)?;
    m.add_function(wrap_pyfunction!(admin_backup_state, m)?)?;
    m.add_function(wrap_pyfunction!(admin_dashboard, m)?)?;
    m.add_function(wrap_pyfunction!(admin_backup_notices, m)?)?;
    m.add_function(wrap_pyfunction!(account_event_list, m)?)?;
    Ok(())
}
