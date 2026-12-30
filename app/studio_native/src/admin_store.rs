//! Administrative changes on the server's transaction. No session disconnect until commit.
use crate::session_store::session_remove;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn end_access<'py>(db: &Obj<'py>, uid: i64) -> PyResult<Vec<Obj<'py>>> {
    let sessions = session_remove(db, uid, db.py().None().bind(db.py()))?;
    db.run("DELETE FROM email_tokens WHERE user_id=?", (uid,))?;
    Ok(sessions)
}

#[pyfunction]
pub(super) fn admin_bind_ldap<'py>(
    db: &Obj<'py>,
    uid: i64,
    guid: &Obj<'py>,
    stamp: &Obj<'py>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    let changed = db.run(
        "UPDATE users SET ldap_guid=?, pw_hash=?, password_reset=NULL \
                        WHERE id=? AND ldap_guid IS NULL",
        (guid, stamp, uid),
    )?;
    if !changed.getattr("rowcount")?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(end_access(db, uid)?))
}

#[pyfunction]
pub(super) fn admin_user_change<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    changes: &Bound<'py, PyDict>,
    keep_admin: &Obj<'py>,
    record: &Obj<'py>,
    revoke_invitations: &Obj<'py>,
) -> PyResult<Option<Vec<Obj<'py>>>> {
    let was = db.one("SELECT is_admin, ldap_guid FROM users WHERE id = ?", (uid,))?;
    let (revoke, end, event) = match crate::maintenance::admin_effects(&was, body) {
        Ok(plan) => plan,
        Err(e) if e.is_instance_of::<PyValueError>(db.py()) => return Ok(None),
        Err(e) => return Err(e),
    };
    if revoke {
        keep_admin.call1((uid,))?;
    }
    let none = db.py().None().into_bound(db.py());
    if !changes.is_empty() {
        let (sql, args) = crate::record_pages::section_update("users", changes, uid, &none)?;
        db.run(&sql, args)?;
    }
    if let Some(event) = event {
        record.call1((uid, event))?;
    }
    let sessions = if end {
        session_remove(db, uid.extract()?, &none)?
    } else {
        Vec::new()
    };
    if revoke {
        revoke_invitations.call1((uid,))?;
    }
    Ok(Some(sessions))
}

#[pyfunction]
pub(super) fn admin_revoke_ldap<'py>(
    db: &Obj<'py>,
    rows: &Obj<'py>,
    saved: &Obj<'py>,
    enter: &Obj<'py>,
    barrier: &Obj<'py>,
    revoke_invitations: &Obj<'py>,
    record: &Obj<'py>,
) -> PyResult<Vec<(i64, Vec<Obj<'py>>)>> {
    if !saved.is_none() {
        db.run(
            "INSERT INTO settings(key,value) VALUES('ldap',?) \
                ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (saved,),
        )?;
    }
    let mut revoked = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let uid = row.get_item(0)?.extract::<i64>()?;
        let changed = db.run(
            "UPDATE users SET disabled=1 WHERE id=? AND ldap_guid=? AND disabled=0",
            (uid, row.get_item(1)?),
        )?;
        if changed.getattr("rowcount")?.is_truthy()? {
            // The caller's ExitStack keeps every barrier until async cleanup is complete.
            enter.call1((barrier.call1((uid,))?,))?;
            let sessions = end_access(db, uid)?;
            revoke_invitations.call1((uid,))?;
            record.call1((uid, "ldap_revoke"))?;
            revoked.push((uid, sessions));
        }
    }
    Ok(revoked)
}

#[pyfunction]
pub(super) fn account_revoke_links(
    db: &Obj<'_>,
    uid: i64,
    count_files: &Obj<'_>,
) -> PyResult<(i64, i64)> {
    let shares = db
        .run(
            "DELETE FROM chat_shares WHERE user_id = ? OR agent_id IN \
                      (SELECT id FROM agents WHERE user_id = ?)",
            (uid, uid),
        )?
        .getattr("rowcount")?
        .extract()?;
    let files = count_files.call1((uid,))?.extract()?;
    db.run("DELETE FROM file_links WHERE user_id = ?", (uid,))?;
    db.run("DELETE FROM project_links WHERE user_id = ?", (uid,))?;
    Ok((shares, files))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(admin_bind_ldap, m)?)?;
    m.add_function(wrap_pyfunction!(admin_user_change, m)?)?;
    m.add_function(wrap_pyfunction!(admin_revoke_ldap, m)?)?;
    m.add_function(wrap_pyfunction!(account_revoke_links, m)?)?;
    Ok(())
}
