//! Session lifecycle, conditional renewal and coalescing of account security events.
use crate::login_forms::{session_change, session_create, session_drop};
use crate::login_records::{event_match, event_writes};
use crate::session_state::{challenges_forget, session_view};
use crate::sqlite::{Db, Obj, apply};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

#[pyfunction]
pub(super) fn session_start<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    csrf: &Obj<'py>,
    now: f64,
    lifetime: f64,
    device: &Obj<'py>,
) -> PyResult<()> {
    apply(
        db,
        session_create(uid, digest, csrf, now, lifetime, device)?,
    )?;
    mark_activity(db, uid, now)
}

pub(super) fn mark_activity(db: &Obj<'_>, uid: i64, now: f64) -> PyResult<()> {
    db.run(
        "UPDATE users SET last_activity = ? WHERE id = ? \
            AND (last_activity IS NULL OR last_activity < ?)",
        (now, uid, now),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn session_load<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    clock: &Obj<'py>,
    renew: bool,
    limits: (f64, f64, f64),
    user: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row=db.one("SELECT u.id, u.login, u.name, u.is_admin, u.theme, u.default_connection_id, u.default_model, \
                    u.disabled, u.screen_lock, u.screen_lock_timeout, s.csrf, s.expires, s.renewed, s.seen \
                    FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (key,))?;
    if row.is_none() {
        return Ok(row);
    }
    let now = clock.call0()?.extract::<f64>()?;
    let (age, grace, lifetime) = limits;
    let session = session_view(&row, now, renew, age, grace, user)?.into_bound_py_any(db.py())?;
    if let Some((sql, args)) = session_change(&session, key, now, lifetime)? {
        db.run(sql, args)?;
    }
    Ok(session)
}

#[pyfunction]
pub(super) fn session_remove<'py>(
    db: &Obj<'py>,
    user_id: i64,
    keep: &Obj<'py>,
) -> PyResult<Vec<Obj<'py>>> {
    let (sql, args) = session_drop(user_id, keep)?;
    db.run(sql, args)?
        .try_iter()?
        .map(|row| row?.get_item("digest"))
        .collect()
}

#[pyfunction]
pub(super) fn session_forget<'py>(
    uid: i64,
    digests: &Obj<'py>,
    close: &Obj<'py>,
    forget: &Obj<'py>,
    challenges: &Bound<'py, PyDict>,
) -> PyResult<()> {
    let kwargs = obj!(digests.py(),"close_computers"=>true);
    let expired = PySet::empty(digests.py())?;
    for digest in digests.try_iter()? {
        let digest = digest?;
        close.call((uid, &digest), Some(&kwargs))?;
        forget.call1((uid, &digest))?;
        expired.add(digest)?;
    }
    challenges_forget(challenges, expired.as_any())
}

#[pyfunction]
pub(super) fn session_remember<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    user_agent: Option<&str>,
    address: &Obj<'py>,
    device: &Obj<'py>,
) -> PyResult<()> {
    let (browser, os, model) = crate::devices::session_device(user_agent);
    // Missing headers from old clients must not erase known device details.
    db.run("UPDATE sessions SET browser = COALESCE(?1, browser), os = COALESCE(?2, os), \
            model = COALESCE(?3, model), ip = COALESCE(?4, ip), device = COALESCE(?5, device) WHERE digest = ?6 AND \
            (browser IS NOT COALESCE(?1, browser) OR os IS NOT COALESCE(?2, os) OR model IS NOT COALESCE(?3, model) \
            OR ip IS NOT COALESCE(?4, ip) OR device IS NOT COALESCE(?5, device))", (browser,os,model,address,device,digest))?;
    Ok(())
}

#[pyfunction]
pub(super) fn session_event<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    fields: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
    now: f64,
    noisy: &Obj<'py>,
    limits: (isize, f64, Obj<'py>, f64, i64),
) -> PyResult<()> {
    let (detail, device, session, ip) = fields;
    let (length, collapse, maximum, age, keep) = limits;
    let (detail, lookup) = event_match(
        uid,
        kind,
        &detail,
        &session,
        &ip,
        now,
        (length, collapse),
        noisy,
    )?;
    let previous = match lookup {
        Some((sql, args)) => db.one(sql, args)?,
        None => db.py().None().into_bound(db.py()),
    };
    apply(
        db,
        event_writes(
            uid,
            kind,
            (detail, device, session, ip),
            now,
            &previous,
            noisy,
            (maximum, age, keep),
        )?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_start, m)?)?;
    m.add_function(wrap_pyfunction!(session_load, m)?)?;
    m.add_function(wrap_pyfunction!(session_remove, m)?)?;
    m.add_function(wrap_pyfunction!(session_forget, m)?)?;
    m.add_function(wrap_pyfunction!(session_remember, m)?)?;
    m.add_function(wrap_pyfunction!(session_event, m)?)?;
    Ok(())
}
