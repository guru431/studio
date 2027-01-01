//! Login, email codes, invitations and recovery on the caller's connection.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn login_failure_count<'py>(db: &Obj<'py>, actor: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT count(*) FROM auth_attempts WHERE actor=?", (actor,))?
        .get_item(0)
}

#[pyfunction]
pub(super) fn login_mail_setting<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT email_codes FROM users WHERE id=?", (uid,))
}

#[pyfunction]
pub(super) fn mail_refund<'py>(db: &Obj<'py>, key: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE email_limits SET count=count-1 WHERE key = ? AND count > 0",
        (key,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mail_invitation_rows<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run("SELECT * FROM invitations ORDER BY created DESC, id", ())
}

#[pyfunction]
pub(super) fn mail_cancel_invitations<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE invitations SET revoked=?,token_hash=NULL WHERE invited_by=? AND accepted IS NULL AND \
        revoked IS NULL", (now, uid))?;
    Ok(())
}

#[pyfunction]
pub(super) fn mail_set_notice<'py>(
    db: &Obj<'py>,
    enabled: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE users SET login_notice=? WHERE id=?", (enabled, uid))?;
    Ok(())
}

#[pyfunction]
pub(super) fn mail_recipient<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT email FROM users WHERE id = ?", (uid,))
}

#[pyfunction]
pub(super) fn mail_consume<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run("DELETE FROM email_tokens WHERE digest = ?", (digest,))?
        .getattr("rowcount")
}

#[pyfunction]
pub(super) fn mail_consume_bridge<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "DELETE FROM email_tokens WHERE user_id = ? AND kind = 'bridge' AND EXISTS (SELECT 1 FROM \
        email_tokens WHERE digest = ?)",
        (uid, digest),
    )?
    .getattr("rowcount")
}

#[pyfunction]
pub(super) fn mail_registered<'py>(db: &Obj<'py>, email: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT 1 FROM users WHERE email=?", (email,))
}

#[pyfunction]
pub(super) fn mail_display_link<'py>(
    db: &Obj<'py>,
    admin: &Obj<'py>,
    now: &Obj<'py>,
    expires: &Obj<'py>,
    digest: &Obj<'py>,
    invite_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run("UPDATE invitations SET invited_by=?,created=?,expires=?,token_hash=?,sent=1,manual=1 WHERE \
        id=? AND accepted IS NULL AND revoked IS NULL", (admin, now, expires, digest, invite_id))?.getattr("rowcount")
}

#[pyfunction]
pub(super) fn mail_active_invitation<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM invitations WHERE token_hash=? AND accepted IS NULL AND revoked IS NULL AND \
        sent=1 AND expires>?",
        (digest, now),
    )
}

#[pyfunction]
pub(super) fn mail_recovery_account<'py>(db: &Obj<'py>, identity: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT id,email FROM users WHERE (login=? OR email=?) AND disabled=0 AND email IS NOT NULL \
        AND ldap_guid IS NULL", (identity, identity))
}

#[pyfunction]
pub(super) fn mail_current_address<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    email: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one("SELECT 1 FROM users WHERE id=? AND email=?", (uid, email))
}

#[pyfunction]
pub(super) fn mail_notice_account<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT email, timezone FROM users WHERE id=? AND disabled=0",
        (uid,),
    )
}

#[pyfunction]
pub(super) fn authenticator_record<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT totp_secret FROM users WHERE id = ?", (uid,))
}

#[pyfunction]
pub(super) fn authenticator_redeem<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    digest: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "DELETE FROM totp_backup WHERE user_id = ? AND digest = ?",
        (uid, digest),
    )?
    .getattr("rowcount")
}

#[pyfunction]
pub(super) fn authenticator_remaining<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT count(*) FROM totp_backup WHERE user_id = ?", (uid,))?
        .get_item(0)
}

#[pyfunction]
pub(super) fn authenticator_login<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT login FROM users WHERE id = ?", (uid,))?
        .get_item(0)
}

#[pyfunction]
pub(super) fn authenticator_challenge<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM email_tokens WHERE digest = ? AND kind = 'totp'",
        (digest,),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(login_failure_count, m)?)?;
    m.add_function(wrap_pyfunction!(login_mail_setting, m)?)?;
    m.add_function(wrap_pyfunction!(mail_refund, m)?)?;
    m.add_function(wrap_pyfunction!(mail_invitation_rows, m)?)?;
    m.add_function(wrap_pyfunction!(mail_cancel_invitations, m)?)?;
    m.add_function(wrap_pyfunction!(mail_set_notice, m)?)?;
    m.add_function(wrap_pyfunction!(mail_recipient, m)?)?;
    m.add_function(wrap_pyfunction!(mail_consume, m)?)?;
    m.add_function(wrap_pyfunction!(mail_consume_bridge, m)?)?;
    m.add_function(wrap_pyfunction!(mail_registered, m)?)?;
    m.add_function(wrap_pyfunction!(mail_display_link, m)?)?;
    m.add_function(wrap_pyfunction!(mail_active_invitation, m)?)?;
    m.add_function(wrap_pyfunction!(mail_recovery_account, m)?)?;
    m.add_function(wrap_pyfunction!(mail_current_address, m)?)?;
    m.add_function(wrap_pyfunction!(mail_notice_account, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_record, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_redeem, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_remaining, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_login, m)?)?;
    m.add_function(wrap_pyfunction!(authenticator_challenge, m)?)?;
    Ok(())
}
