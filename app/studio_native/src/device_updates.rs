//! Session locks, PIN compare-and-swap and device notifications.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn screen_session<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT u.screen_lock, u.screen_lock_sections, u.screen_lock_timeout, u.disabled, s.seen, \
        s.expires, s.user_id FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = \
        ?",
        (digest,),
    )
}

#[pyfunction]
fn notify_disconnect<'py>(db: &Obj<'py>, uid: &Obj<'py>, digest: &Obj<'py>) -> PyResult<()> {
    db.run(
        "DELETE FROM ntfy_devices WHERE user_id = ? AND digest = ?",
        (uid, digest),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn notify_live_session<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    uid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM sessions WHERE digest = ? AND user_id = ? AND expires > \
        ?",
        (digest, uid, now),
    )
}

#[pyfunction]
pub(super) fn notify_unsubscribe<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run("DELETE FROM push_subs WHERE digest = ?", (digest,))?
        .getattr("rowcount")
}

#[pyfunction]
pub(super) fn notify_clear_subscriptions<'py>(db: &Obj<'py>) -> PyResult<()> {
    db.run("DELETE FROM push_subs", ())?;
    Ok(())
}

#[pyfunction]
pub(super) fn notify_expire_endpoint<'py>(db: &Obj<'py>, endpoint: &Obj<'py>) -> PyResult<()> {
    db.run("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn notify_endpoint<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT endpoint FROM push_subs WHERE digest = ?", (digest,))
}

#[pyfunction]
pub(super) fn notify_live_chat<'py>(db: &Obj<'py>, chat_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM chats WHERE id = ? AND deleted IS NULL",
        (chat_id,),
    )
}

#[pyfunction]
pub(super) fn account_timezone<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT timezone FROM users WHERE id = ?", (uid,))?
        .get_item(0)
}

#[pyfunction]
pub(super) fn screen_seen<'py>(db: &Obj<'py>, value: &Obj<'py>, digest: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE sessions SET seen = ?, active = COALESCE(?, active) WHERE digest = \
        ?",
        (value, value, digest),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn screen_clear_presence<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE sessions SET present = NULL WHERE digest = ?",
        (digest,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn screen_reset_failures<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    db.run("UPDATE users SET pin_fails = 0 WHERE id = ?", (uid,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn screen_mobile<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<()> {
    db.run("UPDATE sessions SET mobile = 1 WHERE digest = ?", (digest,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn screen_delete_pin<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run(
        "UPDATE users SET pin_hash = NULL WHERE id = ? AND pin_hash IS NOT \
        NULL",
        (uid,),
    )?
    .getattr("rowcount")
}

#[pyfunction]
pub(super) fn screen_set_pin<'py>(
    db: &Obj<'py>,
    hash: &Obj<'py>,
    uid: &Obj<'py>,
    confirmed: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "UPDATE users SET pin_hash=? WHERE id=? AND pw_hash=? AND disabled=0",
        (hash, uid, confirmed),
    )?
    .getattr("rowcount")
}

#[pyfunction]
pub(super) fn screen_upgrade_pin<'py>(
    db: &Obj<'py>,
    hash: &Obj<'py>,
    uid: &Obj<'py>,
    stored: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "UPDATE users SET pin_fails=0, pin_hash=? WHERE id=? AND pin_hash=? AND \
        disabled=0",
        (hash, uid, stored),
    )?
    .getattr("rowcount")
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(screen_session, m)?)?;
    m.add_function(wrap_pyfunction!(notify_disconnect, m)?)?;
    m.add_function(wrap_pyfunction!(notify_live_session, m)?)?;
    m.add_function(wrap_pyfunction!(notify_unsubscribe, m)?)?;
    m.add_function(wrap_pyfunction!(notify_clear_subscriptions, m)?)?;
    m.add_function(wrap_pyfunction!(notify_expire_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(notify_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(notify_live_chat, m)?)?;
    m.add_function(wrap_pyfunction!(account_timezone, m)?)?;
    m.add_function(wrap_pyfunction!(screen_seen, m)?)?;
    m.add_function(wrap_pyfunction!(screen_clear_presence, m)?)?;
    m.add_function(wrap_pyfunction!(screen_reset_failures, m)?)?;
    m.add_function(wrap_pyfunction!(screen_mobile, m)?)?;
    m.add_function(wrap_pyfunction!(screen_delete_pin, m)?)?;
    m.add_function(wrap_pyfunction!(screen_set_pin, m)?)?;
    m.add_function(wrap_pyfunction!(screen_upgrade_pin, m)?)?;
    Ok(())
}
