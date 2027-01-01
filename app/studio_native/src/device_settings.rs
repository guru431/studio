//! Account identity, notification settings and login challenges.
use crate::device_updates::account_timezone;
use crate::notices::{notice_prefs, notice_values};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn notify_preferences<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
    kinds: &Obj<'py>,
    default: i64,
) -> PyResult<Bound<'py, PyDict>> {
    let row = db.one(
        "SELECT off, quiet_from, quiet_to, remind FROM notify_prefs WHERE digest = ?",
        (digest,),
    )?;
    let zone = account_timezone(db, uid)?;
    notice_prefs(&row, zone.extract()?, kinds, default)
}

#[pyfunction]
pub(super) fn notify_save_preferences<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<()> {
    let (off, start, end, remind) = notice_values(body)?;
    db.run("INSERT INTO notify_prefs(digest, user_id, off, quiet_from, quiet_to, remind) VALUES (?, ?, ?, ?, ?, ?) \
        ON CONFLICT(digest) DO UPDATE SET off = excluded.off, quiet_from = excluded.quiet_from, \
        quiet_to = excluded.quiet_to, remind = excluded.remind",(digest,uid,off,start,end,remind))?;
    Ok(())
}

#[pyfunction]
pub(super) fn mail_code_setting(db: &Obj<'_>, uid: &Obj<'_>, enabled: bool) -> PyResult<()> {
    db.run(
        "UPDATE users SET email_codes=? WHERE id=?",
        (enabled as u8, uid),
    )?;
    db.run(
        "DELETE FROM email_tokens WHERE user_id=? AND kind IN ('login','bridge')",
        (uid,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn session_end(db: &Obj<'_>, digest: &Obj<'_>) -> PyResult<Option<i64>> {
    let rows = db.all(
        "DELETE FROM sessions WHERE digest = ? RETURNING user_id",
        (digest,),
    )?;
    if rows.is_truthy()? {
        Ok(Some(rows.get_item(0)?.get_item("user_id")?.extract()?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn session_device_kind(db: &Obj<'_>, digest: &Obj<'_>) -> PyResult<Option<String>> {
    let row = db.one(
        "SELECT device, mobile FROM sessions WHERE digest = ?",
        (digest,),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    let device = row.get_item("device")?;
    if device.is_truthy()? {
        return device.extract();
    }
    Ok(row.get_item("mobile")?.is_truthy()?.then(|| "phone".into()))
}

#[pyfunction]
pub(super) fn login_identity<'py>(db: &Obj<'py>, value: &Obj<'py>) -> PyResult<Obj<'py>> {
    let row = db.one(
        "SELECT login FROM users WHERE login=? OR email=?",
        (value, value),
    )?;
    if row.is_none() {
        Ok(value.clone())
    } else {
        row.get_item(0)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(notify_preferences, m)?)?;
    m.add_function(wrap_pyfunction!(notify_save_preferences, m)?)?;
    m.add_function(wrap_pyfunction!(mail_code_setting, m)?)?;
    m.add_function(wrap_pyfunction!(session_end, m)?)?;
    m.add_function(wrap_pyfunction!(session_device_kind, m)?)?;
    m.add_function(wrap_pyfunction!(login_identity, m)?)?;
    Ok(())
}
