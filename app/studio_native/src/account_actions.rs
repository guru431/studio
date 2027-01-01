//! Account ownership, local administration and session management.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn account_label<'py>(
    db: &Obj<'py>,
    label: &Obj<'py>,
    digest: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE sessions SET label = ? WHERE digest = ? AND user_id = ?",
        (label, digest, uid),
    )?;
    Ok(())
}

#[pyfunction]
fn account_dismiss_reset<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE users SET password_reset = NULL WHERE id = ?",
        (uid,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn account_disable<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    db.run("UPDATE users SET disabled = 1 WHERE id = ?", (uid,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn account_delete(db: &Obj<'_>, uid: i64, sequence: &str) -> PyResult<()> {
    db.run(
        "DELETE FROM settings WHERE key=?",
        (format!("youtube_cookies:{uid}"),),
    )?;
    crate::sqlite::retire_account_id(db, sequence, uid)?;
    db.run("DELETE FROM users WHERE id = ?", (uid,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn account_last_admin<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT 1 FROM users WHERE id = ? AND is_admin=1 AND disabled=0 AND ldap_guid IS NULL AND NOT \
        EXISTS (SELECT 1 FROM users WHERE is_admin=1 AND disabled=0 AND ldap_guid IS NULL AND id != \
        ?)", (uid, uid))
}

#[pyfunction]
pub(super) fn account_active_login<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT login FROM users WHERE id = ? AND disabled = 0",
        (uid,),
    )
}

#[pyfunction]
pub(super) fn account_share_token<'py>(
    db: &Obj<'py>,
    share_id: &Obj<'py>,
    uid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT token_enc FROM chat_shares WHERE id = ? AND user_id = ? AND (expires IS NULL OR \
        expires > ?)",
        (share_id, uid, now),
    )
}

#[pyfunction]
pub(super) fn account_remove_share<'py>(
    db: &Obj<'py>,
    share_id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "DELETE FROM chat_shares WHERE id = ? AND user_id = ? RETURNING agent_id, \
        item_kind",
        (share_id, uid),
    )
}

#[pyfunction]
pub(super) fn account_link_count<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    file_time: &Obj<'py>,
    project_time: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one("SELECT (SELECT COUNT(*) FROM file_links WHERE user_id = ? AND revoked IS NULL AND expires > \
        ?) + (SELECT COUNT(*) FROM project_links WHERE user_id=? AND expires>? AND \
        coalesce(remaining,1)>0)", (uid, file_time, uid, project_time))?.get_item(0)
}

#[pyfunction]
pub(super) fn account_exa_key<'py>(db: &Obj<'py>, key: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    db.run("UPDATE users SET exa_key = ? WHERE id = ?", (key, uid))?;
    Ok(())
}

#[pyfunction]
pub(super) fn account_queued_deletions<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT COUNT(*) FROM cleaner_deletions WHERE user_id = ?",
        (uid,),
    )?
    .get_item(0)
}

#[pyfunction]
pub(super) fn account_directory_guid<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT ldap_guid FROM users WHERE id=?", (uid,))?
        .get_item(0)
}

#[pyfunction]
pub(super) fn admin_cli_result<'py>(
    db: &Obj<'py>,
    kind: &Obj<'py>,
    now: &Obj<'py>,
    ok: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT OR REPLACE INTO studio_android_checks(kind,checked,ok) VALUES(?,?,?)",
        (kind, now, ok),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn admin_save_allowlist<'py>(
    db: &Obj<'py>,
    entries: &Obj<'py>,
    comments: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT INTO settings(key, value) VALUES ('allowlist', ?), ('allowlist_comments', ?) ON \
        CONFLICT(key) DO UPDATE SET value = excluded.value",
        (entries, comments),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn admin_replace_policy<'py>(
    db: &Obj<'py>,
    sid: i64,
    rules: &Bound<'py, PyDict>,
) -> PyResult<usize> {
    let rows = crate::admin_view::admin_policy_rows(sid, rules)?;
    db.run("DELETE FROM mcp_tool_policy WHERE server_id = ?", (sid,))?;
    db.batch(
        "INSERT INTO mcp_tool_policy(server_id, tool, open_world, confirm) VALUES (?, ?, ?, ?)",
        &rows,
    )?;
    Ok(rows.len())
}

#[pyfunction]
fn admin_cli_checks<'py>(db: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(db.py());
    for row in db
        .run("SELECT kind, checked, ok FROM studio_android_checks", ())?
        .try_iter()?
    {
        let row = row?;
        result.set_item(row.get_item("kind")?,obj!(db.py(),"ok"=>row.get_item("ok")?.is_truthy()?,"checked"=>row.get_item("checked")?))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn admin_directory_row<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT ldap_guid FROM users WHERE id=?", (uid,))
}

#[pyfunction]
pub(super) fn admin_present_users<'py>(db: &Obj<'py>, now: f64, since: f64) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT DISTINCT user_id FROM sessions WHERE expires > ? AND present > ?",
        (now, since),
    )
}

#[pyfunction]
pub(super) fn directory_enabled_accounts<'py>(db: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all(
        "SELECT id, ldap_guid FROM users WHERE ldap_guid IS NOT NULL AND disabled=0",
        (),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(account_label, m)?)?;
    m.add_function(wrap_pyfunction!(account_dismiss_reset, m)?)?;
    m.add_function(wrap_pyfunction!(account_disable, m)?)?;
    m.add_function(wrap_pyfunction!(account_delete, m)?)?;
    m.add_function(wrap_pyfunction!(account_last_admin, m)?)?;
    m.add_function(wrap_pyfunction!(account_active_login, m)?)?;
    m.add_function(wrap_pyfunction!(account_share_token, m)?)?;
    m.add_function(wrap_pyfunction!(account_remove_share, m)?)?;
    m.add_function(wrap_pyfunction!(account_link_count, m)?)?;
    m.add_function(wrap_pyfunction!(account_exa_key, m)?)?;
    m.add_function(wrap_pyfunction!(account_queued_deletions, m)?)?;
    m.add_function(wrap_pyfunction!(account_directory_guid, m)?)?;
    m.add_function(wrap_pyfunction!(admin_cli_result, m)?)?;
    m.add_function(wrap_pyfunction!(admin_save_allowlist, m)?)?;
    m.add_function(wrap_pyfunction!(admin_replace_policy, m)?)?;
    m.add_function(wrap_pyfunction!(admin_cli_checks, m)?)?;
    m.add_function(wrap_pyfunction!(admin_directory_row, m)?)?;
    m.add_function(wrap_pyfunction!(directory_enabled_accounts, m)?)?;
    Ok(())
}
