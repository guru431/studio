//! Service settings and local database maintenance.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn service_put_setting<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    value: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = \
        excluded.value",
        (key, value),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn service_init_setting<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    value: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
        (key, value),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn operator_account<'py>(db: &Obj<'py>, login: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id, pw_hash, ldap_guid FROM users WHERE login = ?",
        (login,),
    )
}

#[pyfunction]
pub(super) fn operator_create<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    login: &Obj<'py>,
    password_hash: &Obj<'py>,
    now: &Obj<'py>,
    email: &Obj<'py>,
    theme: &Obj<'py>,
) -> PyResult<()> {
    db.run("INSERT INTO users(id, login, name, pw_hash, is_admin, created, email, theme) VALUES (?, ?, \
        ?, ?, 1, ?, ?, ?)", (uid, login, login, password_hash, now, email, theme))?;
    Ok(())
}

#[pyfunction]
pub(super) fn service_setting<'py>(db: &Obj<'py>, key: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT value FROM settings WHERE key = ?", (key,))
}

#[pyfunction]
pub(super) fn snapshot_media<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run("SELECT user_id, id, rel_path, has_thumb FROM media", ())
}

#[pyfunction]
pub(super) fn operator_account_id<'py>(db: &Obj<'py>, login: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT id FROM users WHERE login=?", (login,))
}

#[pyfunction]
pub(super) fn snapshot_schema<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("PRAGMA user_version", ())?.get_item(0)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(service_put_setting, m)?)?;
    m.add_function(wrap_pyfunction!(service_init_setting, m)?)?;
    m.add_function(wrap_pyfunction!(operator_account, m)?)?;
    m.add_function(wrap_pyfunction!(operator_create, m)?)?;
    m.add_function(wrap_pyfunction!(service_setting, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_media, m)?)?;
    m.add_function(wrap_pyfunction!(operator_account_id, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_schema, m)?)?;
    Ok(())
}
