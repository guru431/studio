//! Маршрутизация вложений, восстановление после отката и ручные контексты Cleaner.
use crate::cleaner_context::{cleaner_context_writes, cleaner_manual_rollback, cleaner_stalls};
use crate::cleaner_data::cleaner_manual_status;
use crate::sqlite::apply;
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);

#[path = "cleaner_manual.rs"]
pub(crate) mod manual;

// Before starting schema 65, lock routed credentials without overwriting the first
// snapshot. When returning, restore only untouched placeholders.
const ROLLBACK_66: &str = "BEGIN;
INSERT OR IGNORE INTO cleaner_rollback(connection_id, token_enc)
  SELECT id, token_enc FROM connections WHERE token_enc != X'00' AND
    (via_cleaner = 1 OR EXISTS (SELECT 1 FROM settings WHERE key = 'cleaner_gateway'));
UPDATE connections SET token_enc = X'00' WHERE id IN (SELECT connection_id FROM cleaner_rollback);
COMMIT;
";

const FORWARD_66: &str = "BEGIN;
UPDATE connections SET token_enc = (SELECT b.token_enc FROM cleaner_rollback b WHERE b.connection_id = connections.id)
 WHERE token_enc = X'00' AND id IN (SELECT connection_id FROM cleaner_rollback);
DELETE FROM cleaner_rollback;
COMMIT;
";

#[pyfunction]
fn cleaner_recover_keys<'py>(db: &Obj<'py>, script: &Obj<'py>) -> PyResult<i64> {
    let count = db
        .one("SELECT count(*) FROM cleaner_rollback", ())?
        .get_item(0)?
        .extract::<i64>()?;
    if count != 0 {
        db.call_method1("executescript", (script,))?;
    }
    Ok(count)
}

#[pyfunction]
fn cleaner_recover_policy<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    key: &Obj<'py>,
    saved: &Obj<'py>,
    settings: &Obj<'py>,
    policy: &Obj<'py>,
) -> PyResult<()> {
    if !row.is_none() && !saved.call1((row,))?.is_truthy()? {
        let config = settings.call0()?;
        if !config.get_item("reenter")?.is_truthy()? {
            let value = policy.call1((row.get_item("value")?, config))?;
            db.run(
                "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                (key, value),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn cleaner_private_upload<'py>(
    db: &Obj<'py>,
    attachment: &Obj<'py>,
    routed: &Obj<'py>,
) -> PyResult<bool> {
    let row=db.one("SELECT a.user_id, a.cleaner_used, c.connection_id FROM attachments a \
        LEFT JOIN messages m ON m.id = a.message_id LEFT JOIN chats c ON c.id = m.chat_id WHERE a.id = ?",(attachment,))?;
    Ok(!row.is_none()
        && (row.get_item("cleaner_used")?.is_truthy()?
            || routed
                .call1((row.get_item("user_id")?, row.get_item("connection_id")?))?
                .is_truthy()?))
}

#[pyfunction]
pub(super) fn cleaner_public_endpoint<'py>(
    address: &Obj<'py>,
    allowed: &Obj<'py>,
    url: &Obj<'py>,
    ip: &Obj<'py>,
) -> PyResult<bool> {
    if !allowed.call1((address,))?.is_truthy()? {
        return Ok(true);
    }
    // Keep the exact URL parser and IP classification used by the HTTP client.
    let parsed = url
        .call1((address,))
        .and_then(|value| ip.call1((value.getattr("host")?,)));
    match parsed {
        Ok(value) => value.getattr("is_global")?.is_truthy(),
        Err(err) if err.is_instance_of::<PyValueError>(address.py()) => Ok(true),
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(super) fn cleaner_speech_blocked<'py>(
    uid: i64,
    dialog: &Obj<'py>,
    conn: &Obj<'py>,
    routed: bool,
    chat: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<bool> {
    let (connection, external, via) = checks;
    let cid = if chat.is_none() {
        dialog.clone()
    } else {
        connection.call1((uid, chat))?
    };
    Ok(external.call1((conn,))?.is_truthy()? && (routed || via.call1((uid, cid))?.is_truthy()?))
}

#[pyfunction]
pub(super) fn cleaner_stalled_by_owner<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let rows = db.run(
        "SELECT base_url, COUNT(*) AS n FROM cleaner_deletions WHERE user_id = ? AND retry_at > ? \
        GROUP BY base_url ORDER BY base_url",
        (uid, now),
    )?;
    cleaner_stalls(&rows)
}

#[pyfunction]
pub(super) fn cleaner_manual_info<'py>(
    legacy: &Obj<'py>,
    address: &str,
    allowed: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let permit = !address.is_empty() && allowed.call1((address,))?.is_truthy()?;
    let old = if legacy.is_truthy()? {
        legacy.get_item("base_url")?.extract::<Option<String>>()?
    } else {
        None
    };
    cleaner_manual_status(legacy.py(), address, permit, old.as_deref())
}

#[pyfunction]
pub(super) fn cleaner_begin_manual<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    uid: &Obj<'py>,
    connection: &Obj<'py>,
    credentials: Pair<'py>,
    created: &Obj<'py>,
) -> PyResult<()> {
    let key = (
        PyString::new(db.py(), "manual").into_any(),
        id.clone(),
        connection.clone(),
    );
    apply(
        db,
        cleaner_context_writes(key, id, uid, id, credentials, created, (false, false))?,
    )
}

#[pyfunction]
pub(crate) fn cleaner_cancel_manual<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    uid: &Obj<'py>,
    address: &Obj<'py>,
    encrypted: &Obj<'py>,
    created: &Obj<'py>,
) -> PyResult<()> {
    apply(
        db,
        cleaner_manual_rollback(id, uid, address, encrypted, created)?,
    )
}

#[pyfunction]
pub(super) fn cleaner_configuration<'py>(
    db: &Obj<'py>,
    policy: &Obj<'py>,
    settings: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT value, (SELECT value FROM settings WHERE key = ?) AS policy FROM settings WHERE key \
        = ?",
        (policy, settings),
    )
}

#[pyfunction]
pub(super) fn cleaner_restore_settings<'py>(
    db: &Obj<'py>,
    keys: Pair<'py>,
    settings: &Obj<'py>,
    policy: Pair<'py>,
    log: &Obj<'py>,
) -> PyResult<()> {
    let restored = cleaner_recover_keys(db, &PyString::new(db.py(), FORWARD_66))?;
    if restored != 0 {
        log.call_method1(
            "info",
            ("cleaner: после отката возвращено ключей %d", restored),
        )?;
    }
    let row = cleaner_configuration(db, &keys.1, &keys.0)?;
    cleaner_recover_policy(db, &row, &keys.1, &policy.0, settings, &policy.1)
}

#[pyfunction]
pub(super) fn cleaner_chat_connection<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT connection_id FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid),
    )
}

#[pyfunction]
pub(super) fn cleaner_forget_route<'py>(
    db: &Obj<'py>,
    resource: &Obj<'py>,
    item: &Obj<'py>,
    connection: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM cleaner_contexts WHERE resource = ? AND item_id = ? AND connection_id = ? AND \
        id IN (SELECT id FROM cleaner_route_contexts)",
        (resource, item, connection),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn cleaner_manual_active<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM cleaner_manual_access WHERE user_id = ? AND active = 1",
        (uid,),
    )
}

#[pyfunction]
pub(super) fn cleaner_manual_context<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ? AND id = ?",
        (uid, chat),
    )
}

#[pyfunction]
pub(crate) fn cleaner_manual_delete<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM cleaner_contexts WHERE resource = 'manual' AND id = ? AND user_id = ?",
        (chat, uid),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_restore_settings, m)?)?;
    m.add("CLEANER_ROLLBACK_66", ROLLBACK_66)?;
    m.add("CLEANER_FORWARD_66", FORWARD_66)?;
    manual::register(m)?;
    m.add_function(wrap_pyfunction!(cleaner_recover_keys, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_recover_policy, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_private_upload, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_public_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_speech_blocked, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_stalled_by_owner, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_info, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_begin_manual, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_cancel_manual, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_configuration, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_chat_connection, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_forget_route, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_active, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_context, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_delete, m)?)?;
    Ok(())
}
