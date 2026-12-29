//! Atomic parts of profile and session management. Disconnect clients only after commit.
use crate::account_changes::{emergency_deletions, history_deletions};
use crate::account_view::{profile_defaults, profile_views};
use crate::agent_json::default_json;
use crate::session_store::session_remove;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn account_session_list<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: f64,
    current: &Obj<'py>,
    handle: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let rows = db.all(
        "SELECT s.digest, s.created, COALESCE(s.active, s.seen) AS active, s.device, s.mobile, \
        s.browser, s.os, s.model, s.label, s.ip, \
        EXISTS (SELECT 1 FROM push_subs p WHERE p.digest = s.digest) AS push, \
        EXISTS (SELECT 1 FROM ntfy_devices n WHERE n.digest = s.digest AND n.enabled = 1) AS ntfy \
        FROM sessions s WHERE s.user_id = ? AND s.expires > ?",
        (uid, now),
    )?;
    let cards = crate::delivery_rules::session_cards(rows.cast::<PyList>()?, current, handle)?;
    Ok(obj!(db.py(),"items"=>cards))
}

#[pyfunction]
pub(super) fn account_session_key<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: f64,
    sid: &str,
    handle: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let rows = db.run(
        "SELECT digest FROM sessions WHERE user_id = ? AND expires > ?",
        (uid, now),
    )?;
    for row in rows.try_iter()? {
        let digest = row?.get_item("digest")?;
        if handle.call1((&digest,))?.eq(sid)? {
            return Ok(Some(digest));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn account_emergency<'py>(
    db: &Obj<'py>,
    uid: i64,
    agents: bool,
) -> PyResult<(Vec<Obj<'py>>, Obj<'py>)> {
    for (sql, args) in emergency_deletions(uid) {
        db.run(&sql, args)?;
    }
    let digests = session_remove(db, uid, db.py().None().bind(db.py()))?;
    db.run(
        "DELETE FROM chat_shares WHERE agent_id IN (SELECT id FROM agents WHERE user_id = ?)",
        (uid,),
    )?;
    db.run(
        "UPDATE users SET password_reset = NULL WHERE id = ?",
        (uid,),
    )?;
    let revoked = if agents {
        db.all(
            "DELETE FROM agents WHERE user_id = ? RETURNING id, name",
            (uid,),
        )?
    } else {
        PyList::empty(db.py()).into_any()
    };
    Ok((digests, revoked))
}

#[pyfunction]
fn account_change_password<'py>(
    db: &Obj<'py>,
    uid: i64,
    pw_hash: &Obj<'py>,
    confirmed: &Obj<'py>,
    keep: &Obj<'py>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    let result = db.run(
        "UPDATE users SET pw_hash = ? WHERE id = ? AND pw_hash = ? AND disabled = 0",
        (pw_hash, uid, confirmed),
    )?;
    if result.getattr("rowcount")?.is_truthy()? {
        Ok(Some(session_remove(db, uid, keep)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn account_save_profile<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    changes: &Bound<'py, PyDict>,
    views: Option<&Bound<'py, PyDict>>,
    order: &Obj<'py>,
    choices: Option<&Bound<'py, PyDict>>,
    engines: &Obj<'py>,
) -> PyResult<bool> {
    if let Some(views) = views {
        let old = db
            .one("SELECT views FROM users WHERE id = ?", (uid,))?
            .get_item("views")?;
        let merged = profile_views(&old, views, order)?;
        changes.set_item("views", default_json(merged.as_any())?)?;
    }
    if let Some(choices) = choices {
        let old = db
            .one("SELECT code_defaults FROM users WHERE id = ?", (uid,))?
            .get_item(0)?;
        let Some(merged) = profile_defaults(&old, choices, engines)? else {
            return Ok(false);
        };
        changes.set_item("code_defaults", default_json(merged.as_any())?)?;
    }
    if !changes.is_empty() {
        let (sql, args) = crate::record_pages::section_update(
            "users",
            changes,
            uid,
            db.py().None().bind(db.py()),
        )?;
        db.run(&sql, args)?;
    }
    Ok(true)
}

#[pyfunction]
fn account_clear_history(
    db: &Obj<'_>,
    uid: i64,
    queue: &Obj<'_>,
    preserve: &Obj<'_>,
) -> PyResult<()> {
    queue.call1((
        uid,
        db.run("SELECT id, rel_path FROM media WHERE user_id = ?", (uid,))?,
    ))?;
    let (before, after) = history_deletions(uid);
    for (sql, args) in before {
        db.run(&sql, args)?;
    }
    // Move members' files while their project records still exist.
    preserve.call1((uid,))?;
    for (sql, args) in after {
        db.run(&sql, args)?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(account_session_list, m)?)?;
    m.add_function(wrap_pyfunction!(account_session_key, m)?)?;
    m.add_function(wrap_pyfunction!(account_emergency, m)?)?;
    m.add_function(wrap_pyfunction!(account_change_password, m)?)?;
    m.add_function(wrap_pyfunction!(account_save_profile, m)?)?;
    m.add_function(wrap_pyfunction!(account_clear_history, m)?)?;
    Ok(())
}
