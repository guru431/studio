//! Изменения учётки администратором. Права проверяются после ожидания, сессии отзываются после COMMIT.
use crate::admin_actions::admin_directory_binding;
use crate::admin_store::admin_user_change;
use crate::session_state::admin_changed_fields;
use crate::sqlite::{Obj, write};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn conflict(http: &Obj<'_>, code: &str, message: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(http.call1((
        409,
        obj!(http.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
pub(super) fn admin_link_directory<'py>(
    db: &Obj<'py>,
    uid: i64,
    guid: &Obj<'py>,
    request: &Obj<'py>,
    auth: &Obj<'py>,
    hooks: Four<'py>,
) -> PyResult<()> {
    let py = db.py();
    let (check, new, record, http) = hooks;
    if guid.is_none() {
        return Err(PyErr::from_value(http.call1((422,obj!(py,"code"=>"ldap_user","message"=>"Учётная запись AD с доступом к Studio не найдена")))?));
    }
    auth.call_method1("recheck", (request,))?;
    auth.call_method1("require_admin", (request,))?;
    let result = write(db, false, || {
        match admin_directory_binding(db, uid, guid, &check, &new, &record)? {
            Some(digests) => Ok(digests),
            None => Err(conflict(
                &http,
                "ldap_linked",
                "Учётная запись уже связана с LDAP или удалена",
            )?),
        }
    });
    let digests = match result {
        Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("IntegrityError")?) => {
            return Err(conflict(
                &http,
                "ldap_linked",
                "У этой учётной записи AD уже есть привязка",
            )?);
        }
        other => other?,
    };
    auth.call_method1("forget_sessions", (uid, digests))?;
    Ok(())
}

#[pyfunction]
pub(super) fn admin_authorize_change<'py>(
    uid: &Obj<'py>,
    admin: &Obj<'py>,
    request: &Obj<'py>,
    directory: Option<(Obj<'py>, Obj<'py>)>,
    services: Three<'py>,
) -> PyResult<Obj<'py>> {
    let (check, auth, http) = services;
    if let Some((guid, allowed)) = directory {
        if !allowed.contains(guid)? {
            return Err(conflict(
                &http,
                "ldap_user",
                "Учётная запись AD с доступом к Studio не найдена",
            )?);
        }
        check.call((uid,), Some(&obj!(uid.py(),"allow_disabled"=>true)))?;
    }
    if request.is_none() {
        return Ok(admin.clone());
    }
    auth.call_method1("recheck", (request,))?;
    auth.call_method1("require_admin", (request,))
}

#[pyfunction]
pub(super) fn admin_commit_change<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    admin: &Obj<'py>,
    changes: &Bound<'py, PyDict>,
    hooks: Three<'py>,
    delivery: Three<'py>,
) -> PyResult<()> {
    let py = db.py();
    let (keep, record, revoke) = hooks;
    let (forget, log, http) = delivery;
    let applied = write(db, false, || {
        match admin_user_change(db, uid, body, changes, &keep, &record, &revoke)? {
            Some(digests) => Ok(digests),
            None => Err(conflict(
                &http,
                "ldap_password",
                "Пароль этой учётной записи меняется в Active Directory",
            )?),
        }
    });
    let digests = match applied {
        Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("IntegrityError")?) => {
            return Err(conflict(&http, "taken", "такой логин уже есть")?);
        }
        other => other?,
    };
    forget.call1((uid, digests))?;
    if !body.getattr("password")?.is_none() {
        record.call1((uid, "password_reset"))?;
    }
    log.call_method1(
        "info",
        (
            "администратор %d: пользователь %d изменён (%s)",
            admin.getattr("id")?,
            uid,
            admin_changed_fields(changes)?,
        ),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(admin_link_directory, m)?)?;
    m.add_function(wrap_pyfunction!(admin_authorize_change, m)?)?;
    m.add_function(wrap_pyfunction!(admin_commit_change, m)?)?;
    Ok(())
}
