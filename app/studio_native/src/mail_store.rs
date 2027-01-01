//! State changes for account mail and TOTP. Secret generation and verification
//! remain with the server's security libraries.
use crate::login_records::{login_notice_query, mail_limit, mail_token_valid};
use crate::session_store::session_remove;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn mail_reserve<'py>(
    db: &Obj<'py>,
    now: f64,
    last: f64,
    key: &Obj<'py>,
    cost: i64,
    seconds: f64,
    maximum: i64,
) -> PyResult<(f64, bool)> {
    let (prune, (sql, args)) = mail_limit(now, last, key, cost, seconds, maximum)?;
    let updated = if let Some((query, params)) = prune {
        db.run(query, params)?;
        now
    } else {
        last
    };
    Ok((
        updated,
        db.run(sql, args)?.getattr("rowcount")?.is_truthy()?,
    ))
}

#[pyfunction]
pub(super) fn mail_token_record<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    kind: &str,
    clock: &Obj<'_>,
    attempts: i64,
    digest: &Obj<'_>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT t.*, u.pw_hash, u.ldap_guid, u.email AS current_email FROM email_tokens t \
                    JOIN users u ON u.id=t.user_id WHERE t.digest=? AND t.kind=? AND u.disabled=0",
        (key, kind),
    )?;
    Ok(mail_token_valid(&row, kind, clock, attempts, digest)?.then_some(row))
}

#[pyfunction]
pub(super) fn mail_bridge_record<'py>(
    db: &Obj<'py>,
    uid: i64,
    clock: &Obj<'_>,
    attempts: i64,
    digest: &Obj<'_>,
) -> PyResult<Option<Obj<'py>>> {
    let row=db.one("SELECT t.*,u.pw_hash,u.email AS current_email FROM email_tokens t JOIN users u ON u.id=t.user_id \
                    WHERE t.user_id=? AND t.kind='bridge' AND u.disabled=0 ORDER BY t.created DESC,t.rowid DESC LIMIT 1",(uid,))?;
    Ok(mail_token_valid(&row, "bridge", clock, attempts, digest)?.then_some(row))
}

#[pyfunction]
pub(super) fn mail_code_attempt<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    attempts: i64,
    now: f64,
) -> PyResult<Option<i64>> {
    let row = db.one(
        "UPDATE email_tokens SET attempts = attempts + 1 \
                    WHERE digest = ? AND attempts < ? AND expires > ? RETURNING attempts",
        (digest, attempts, now),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some(attempts - row.get_item("attempts")?.extract::<i64>()?))
}

#[pyfunction]
pub(super) fn mail_invite_accept<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    uid: i64,
    login: &Obj<'py>,
    hashed: &Obj<'py>,
    clock: &Obj<'py>,
    theme: &Obj<'py>,
) -> PyResult<i64> {
    let created=db.run("INSERT INTO users(id,login,name,pw_hash,is_admin,created,email,theme) VALUES (?,?,?,?,?,?,?,?)",
        (uid,login,login,hashed,row.get_item("is_admin")?,clock.call0()?,row.get_item("email")?,theme))?.getattr("lastrowid")?.extract::<i64>()?;
    db.run(
        "UPDATE invitations SET accepted=?,user_id=?,token_hash=NULL WHERE id=?",
        (clock.call0()?, created, row.get_item("id")?),
    )?;
    Ok(created)
}

#[pyfunction]
pub(super) fn mail_recover<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    now: f64,
    hashed: &Obj<'py>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    let removed = db.run(
        "DELETE FROM email_tokens WHERE digest = ? AND expires > ?",
        (row.get_item("digest")?, now),
    )?;
    if !removed.getattr("rowcount")?.is_truthy()? {
        return Ok(None);
    }
    let uid = row.get_item("user_id")?.extract::<i64>()?;
    db.run("UPDATE users SET pw_hash=? WHERE id=?", (hashed, uid))?;
    let digests = session_remove(db, uid, db.py().None().bind(db.py()))?;
    db.run("DELETE FROM email_tokens WHERE user_id=?", (uid,))?;
    Ok(Some(digests))
}

#[pyfunction]
pub(super) fn mail_change<'py>(
    db: &Obj<'py>,
    uid: i64,
    email: &Obj<'py>,
    keep: &Obj<'py>,
) -> PyResult<Vec<Obj<'py>>> {
    db.run("UPDATE users SET email=? WHERE id=?", (email, uid))?;
    db.run("DELETE FROM email_tokens WHERE user_id=?", (uid,))?;
    session_remove(db, uid, keep)
}

#[pyfunction]
fn mail_notice_due<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    device: &Obj<'py>,
    browser: &Obj<'py>,
    ip: &Obj<'py>,
    configured: &Obj<'_>,
    since: &Obj<'py>,
) -> PyResult<bool> {
    notice_due(
        db,
        uid,
        device,
        browser,
        ip,
        || configured.call0()?.is_truthy(),
        || since.call0(),
    )
}

pub(super) fn notice_due<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    device: &Obj<'py>,
    browser: &Obj<'py>,
    ip: &Obj<'py>,
    configured: impl FnOnce() -> PyResult<bool>,
    since: impl FnOnce() -> PyResult<Obj<'py>>,
) -> PyResult<bool> {
    let row = db.one("SELECT login_notice, email FROM users WHERE id=?", (uid,))?;
    if row.is_none()
        || !row.get_item("login_notice")?.is_truthy()?
        || !row.get_item("email")?.is_truthy()?
        || !configured()?
    {
        return Ok(false);
    }
    let (sql, args) = login_notice_query(uid, device, browser, ip, &since()?)?;
    db.one(sql, args)?.get_item(0)?.is_truthy()
}

#[pyfunction]
pub(super) fn authenticator_clear(db: &Obj<'_>, uid: i64) -> PyResult<()> {
    db.run(
        "UPDATE users SET totp_secret = NULL, totp_step = 0 WHERE id = ?",
        (uid,),
    )?;
    db.run("DELETE FROM totp_backup WHERE user_id = ?", (uid,))?;
    db.run(
        "DELETE FROM email_tokens WHERE user_id = ? AND kind = 'totp'",
        (uid,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn authenticator_enable<'py>(
    db: &Obj<'py>,
    uid: i64,
    encrypted: &Obj<'py>,
    step: i64,
    digests: Vec<Obj<'py>>,
) -> PyResult<()> {
    authenticator_clear(db, uid)?;
    db.run(
        "UPDATE users SET totp_secret = ?, totp_step = ? WHERE id = ?",
        (encrypted, step, uid),
    )?;
    db.batch(
        "INSERT INTO totp_backup(user_id, digest) VALUES (?, ?)",
        digests
            .into_iter()
            .map(|digest| (uid, digest))
            .collect::<Vec<_>>(),
    )?;
    // Invalidate pending email logins when switching to an authenticator.
    db.run(
        "DELETE FROM email_tokens WHERE user_id = ? AND kind IN ('login', 'bridge')",
        (uid,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn authenticator_advance<'py>(
    db: &Obj<'py>,
    uid: i64,
    secret: &Obj<'py>,
    code: &Obj<'py>,
    clock: &Obj<'py>,
    matching: &Obj<'py>,
) -> PyResult<bool> {
    let last = db
        .one("SELECT totp_step FROM users WHERE id = ?", (uid,))?
        .get_item(0)?;
    let step = matching.call1((secret, code, clock.call0()?, last))?;
    Ok(!step.is_none()
        && db
            .run(
                "UPDATE users SET totp_step = ? WHERE id = ? AND totp_step < ?",
                (&step, uid, &step),
            )?
            .getattr("rowcount")?
            .eq(1)?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mail_reserve, m)?)?;
    m.add_function(wrap_pyfunction!(mail_token_record, m)?)?;
    m.add_function(wrap_pyfunction!(mail_bridge_record, m)?)?;
    m.add_function(wrap_pyfunction!(mail_code_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(mail_invite_accept, m)?)?;
    m.add_function(wrap_pyfunction!(mail_recover, m)?)?;
    m.add_function(wrap_pyfunction!(mail_change, m)?)?;
    m.add_function(wrap_pyfunction!(mail_notice_due, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_clear, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_enable, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_advance, m)?)?;
    Ok(())
}
