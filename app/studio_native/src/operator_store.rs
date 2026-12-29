//! Local operator commands. Password validation and hashing are performed by the host.
use crate::session_store::session_remove;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn operator_email<'py>(
    db: &Obj<'py>,
    login: &Obj<'py>,
    email: &Obj<'py>,
) -> PyResult<(Option<i64>, Option<&'static str>)> {
    let row = db.one("SELECT id,email FROM users WHERE login=?", (login,))?;
    if row.is_none() || (!row.get_item("email")?.is_none() && row.get_item("email")?.ne(email)?) {
        return Ok((
            None,
            Some("учётка не найдена или почта уже задана; используйте настройки"),
        ));
    }
    let uid = row.get_item("id")?.extract::<i64>()?;
    let changed = db.run(
        "UPDATE users SET email=? WHERE id=? AND (email IS NULL OR email=?)",
        (email, uid, email),
    )?;
    if !changed.getattr("rowcount")?.is_truthy()? {
        return Ok((None, Some("почта уже изменена; используйте настройки")));
    }
    Ok((Some(uid), None))
}

#[pyfunction]
pub(super) fn operator_recover<'py>(
    db: &Obj<'py>,
    uid: i64,
    email: &Obj<'py>,
    codes_off: bool,
    totp_off: bool,
    record: &Obj<'py>,
) -> PyResult<Vec<&'static str>> {
    let detail = obj!(db.py(),"detail"=>"operator");
    let mut done = Vec::new();
    if !email.is_none() {
        db.run("UPDATE users SET email=? WHERE id=?", (email, uid))?;
        record.call((uid, "email_change"), Some(&detail))?;
        done.push("почта заменена");
    }
    if codes_off {
        db.run("UPDATE users SET email_codes=0 WHERE id=?", (uid,))?;
        record.call((uid, "email_codes_off"), Some(&detail))?;
        done.push("коды входа выключены");
    }
    if totp_off {
        db.run(
            "UPDATE users SET totp_secret=NULL, totp_step=0 WHERE id=?",
            (uid,),
        )?;
        db.run("DELETE FROM totp_backup WHERE user_id=?", (uid,))?;
        record.call((uid, "totp_reset"), Some(&detail))?;
        done.push("приложение-аутентификатор сброшено");
    }
    db.run("DELETE FROM email_tokens WHERE user_id=?", (uid,))?;
    session_remove(db, uid, db.py().None().bind(db.py()))?;
    Ok(done)
}

#[pyfunction]
pub(super) fn operator_promote<'py>(db: &Obj<'py>, uid: i64, reset: &Obj<'py>) -> PyResult<bool> {
    let changed = db.run(
        "UPDATE users SET is_admin=1, disabled=0 WHERE id=? AND ldap_guid IS NULL",
        (uid,),
    )?;
    if !changed.getattr("rowcount")?.is_truthy()? {
        return Ok(false);
    }
    if !reset.is_none() {
        db.run(
            "UPDATE users SET pw_hash = ? WHERE id = ?",
            (reset.call0()?, uid),
        )?;
        db.run("DELETE FROM sessions WHERE user_id = ?", (uid,))?;
    }
    Ok(true)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(operator_email, m)?)?;
    m.add_function(wrap_pyfunction!(operator_recover, m)?)?;
    m.add_function(wrap_pyfunction!(operator_promote, m)?)?;
    Ok(())
}
