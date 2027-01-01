//! Reserve attempts before awaiting password verification. Re-read state on completion.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
pub(super) fn login_paused<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    now: f64,
    period: f64,
    maximum: i64,
    bucket: &Obj<'py>,
) -> PyResult<bool> {
    db.run(
        "DELETE FROM auth_attempts WHERE created<=?",
        (now - period,),
    )?;
    db.one(
        "SELECT count(*) FROM auth_attempts WHERE bucket=?",
        (bucket.call1((key,))?,),
    )?
    .get_item(0)?
    .ge(maximum)
}

fn reserve<'py>(
    db: &Obj<'py>,
    key: &Bound<'py, PyTuple>,
    bucket: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<i64> {
    let id = bucket.call1((key,))?;
    let actor = bucket.call1((key.get_slice(0, 2),))?;
    db.run(
        "INSERT INTO auth_attempts(bucket,actor,created) VALUES(?,?,?)",
        (id, actor, clock.call0()?),
    )?
    .getattr("lastrowid")?
    .extract()
}

#[pyfunction]
pub(super) fn login_prepare<'py>(
    db: &Obj<'py>,
    name: &Obj<'py>,
    keys: &Obj<'py>,
    valid: bool,
    bucket: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<(Bound<'py, PyDict>, Obj<'py>)> {
    let attempts = PyDict::new(db.py());
    for key in keys.try_iter()? {
        let key = key?;
        let id = reserve(db, key.cast::<PyTuple>()?, bucket, clock)?;
        attempts.set_item(key, id)?;
    }
    let row = if valid {
        db.one(
            "SELECT id, pw_hash, ldap_guid FROM users WHERE login = ? AND disabled = 0",
            (name,),
        )?
    } else {
        db.py().None().into_bound(db.py())
    };
    Ok((attempts, row))
}

fn forget<'py>(db: &Obj<'py>, attempt: &Obj<'py>) -> PyResult<()> {
    db.run("DELETE FROM auth_attempts WHERE id=?", (attempt,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn login_refund<'py>(db: &Obj<'py>, attempts: &Obj<'py>) -> PyResult<()> {
    for attempt in attempts.try_iter()? {
        forget(db, &attempt?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn login_current<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    stored: &Obj<'py>,
) -> PyResult<bool> {
    Ok(!db
        .one(
            "SELECT 1 FROM users WHERE id = ? AND pw_hash = ? AND disabled = 0",
            (uid, stored),
        )?
        .is_none())
}

#[pyfunction]
pub(super) fn login_success<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    updated: &Obj<'py>,
    bucket: &Obj<'py>,
    name: &Obj<'py>,
    ip: &Obj<'py>,
    attempts: &Bound<'py, PyDict>,
) -> PyResult<Option<Obj<'py>>> {
    let uid = row.get_item("id")?;
    let mut stored = row.get_item("pw_hash")?;
    if !updated.is_none()
        && db
            .run(
                "UPDATE users SET pw_hash=? WHERE id=? AND pw_hash=? AND disabled=0",
                (updated, &uid, &stored),
            )?
            .getattr("rowcount")?
            .is_truthy()?
    {
        stored = updated.clone();
    }
    if !login_current(db, &uid, &stored)? {
        return Ok(None);
    }
    db.run(
        "DELETE FROM auth_attempts WHERE bucket=?",
        (bucket.call1((("pair", name, ip),))?,),
    )?;
    // Only the current request's IP reservation is released, preserving unrelated failures.
    if let Some(attempt) = attempts.get_item(("ip", ip))? {
        forget(db, &attempt)?;
    }
    Ok(Some(uid))
}

#[pyfunction]
pub(super) fn login_confirm_prepare<'py>(
    db: &Obj<'py>,
    uid: i64,
    key: &Bound<'py, PyTuple>,
    bucket: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<(i64, Obj<'py>)> {
    let attempt = reserve(db, key, bucket, clock)?;
    let row = db.one(
        "SELECT pw_hash, ldap_guid FROM users WHERE id = ? AND disabled=0",
        (uid,),
    )?;
    Ok((attempt, row))
}

#[pyfunction]
pub(super) fn login_confirm_finish<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    attempt: &Obj<'py>,
    now: f64,
    key: &Obj<'py>,
    bucket: &Obj<'py>,
) -> PyResult<bool> {
    if db
        .one(
            "SELECT 1 FROM sessions WHERE digest = ? AND user_id = ? AND expires > ?",
            (digest, uid, now),
        )?
        .is_none()
    {
        forget(db, attempt)?;
        return Ok(false);
    }
    db.run(
        "DELETE FROM auth_attempts WHERE bucket=?",
        (bucket.call1((key,))?,),
    )?;
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(login_paused, m)?)?;
    m.add_function(wrap_pyfunction!(login_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(login_refund, m)?)?;
    m.add_function(wrap_pyfunction!(login_current, m)?)?;
    m.add_function(wrap_pyfunction!(login_success, m)?)?;
    m.add_function(wrap_pyfunction!(login_confirm_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(login_confirm_finish, m)?)?;
    Ok(())
}
