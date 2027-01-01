//! Resolve active recipients and device settings without retaining credentials in Rust.
use crate::account_delivery::{backup_alert, push_payload};
use crate::agent_json::default_json;
use crate::notices::{notice_muted, ntfy_settings};
use crate::notification_plans::{
    ntfy_write, push_subscription, reminder_intervals, unread_scans_query,
};
use crate::sqlite::{Db, Obj, apply};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFrozenSet, PySet};

#[pyfunction]
pub(super) fn notify_backup<'py>(
    db: &Obj<'py>,
    key: &str,
    clock: &Obj<'py>,
    stale_after: Option<f64>,
) -> PyResult<Option<(Vec<i64>, Obj<'py>)>> {
    let get = |key: &str| db.one("SELECT value FROM settings WHERE key = ?", (key,));
    let mut row = get(key)?;
    let mut target = key;
    if row.is_none() && stale_after.is_some() {
        target = "backup_first_due";
        let initial = obj!(db.py(),"at"=>clock.call0()?);
        db.run(
            "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
            (target, default_json(initial.as_any())?),
        )?;
        row = get(target)?;
    }
    let Some((marked, problems)) = backup_alert(&row, clock.call0()?.extract()?, stale_after)?
    else {
        return Ok(None);
    };
    let mut admins = Vec::new();
    for row in db
        .run(
            "SELECT id FROM users WHERE is_admin = 1 AND disabled = 0",
            (),
        )?
        .try_iter()?
    {
        admins.push(row?.get_item("id")?.extract::<i64>()?);
    }
    // A replacement result must remain available for the next poll.
    if admins.is_empty()
        || db
            .run(
                "UPDATE settings SET value = ? WHERE key = ? AND value = ?",
                (marked, target, row.get_item("value")?),
            )?
            .getattr("rowcount")?
            .ne(1)?
    {
        return Ok(None);
    }
    Ok(Some((admins, problems)))
}

#[pyfunction]
pub(super) fn notify_device<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    default_server: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let row = db.one(
        "SELECT server, topic, enabled, token_enc IS NOT NULL AS has_token \
                    FROM ntfy_devices WHERE user_id = ? AND digest = ?",
        (uid, digest),
    )?;
    if row.is_none() {
        let old=db.one("SELECT server, topic, token_enc IS NOT NULL AS has_token FROM ntfy_settings WHERE user_id = ?",(uid,))?;
        let hash = crate::digests::sha256_hex(&digest.call_method0("encode")?)?;
        ntfy_settings(&row, &old, default_server, &hash[..32])
    } else {
        ntfy_settings(&row, db.py().None().bind(db.py()), default_server, "")
    }
}

#[pyfunction]
pub(super) fn notify_save<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    server: &str,
    body: &Obj<'py>,
    encrypt: &Obj<'py>,
    language: &Obj<'py>,
) -> PyResult<()> {
    let mut old = db.one(
        "SELECT server, token_enc FROM ntfy_devices WHERE user_id = ? AND digest = ?",
        (uid, digest),
    )?;
    if old.is_none() {
        old = db.one(
            "SELECT server, token_enc FROM ntfy_settings WHERE user_id = ?",
            (uid,),
        )?;
    }
    let token = body.getattr("token")?;
    let encrypted = if token.is_truthy()? {
        encrypt.call1((token,))?
    } else {
        db.py().None().into_bound(db.py())
    };
    let (sql, args) = ntfy_write(uid, digest, server, body, &old, &encrypted, language)?;
    db.run(sql, args)?;
    Ok(())
}

#[pyfunction]
pub(super) fn notify_language<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    fallback: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = db.one(
        "SELECT lang FROM ntfy_devices WHERE digest = ? UNION ALL \
                    SELECT lang FROM push_subs WHERE digest = ? LIMIT 1",
        (digest, digest),
    )?;
    if row.is_truthy()? {
        row.get_item("lang")
    } else {
        Ok(fallback.clone())
    }
}

#[pyfunction]
pub(super) fn notify_languages<'py>(db: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Vec<String>> {
    let rows=db.run("SELECT lang FROM ntfy_devices WHERE digest = ? UNION SELECT lang FROM push_subs WHERE digest = ?",
                    (digest,digest))?;
    crate::delivery_rules::delivery_languages(&rows)
}

#[pyfunction]
pub(super) fn notify_set_language<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    lang: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE ntfy_devices SET lang = ? WHERE digest = ?",
        (lang, digest),
    )?;
    db.run(
        "UPDATE push_subs SET lang = ? WHERE digest = ?",
        (lang, digest),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn notify_subscribe<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    endpoint: &Obj<'py>,
    keys: (Obj<'py>, Obj<'py>),
    now: f64,
    lang: &Obj<'py>,
) -> PyResult<()> {
    apply(
        db,
        push_subscription(uid, digest, endpoint, keys, now, lang)?,
    )
}

#[pyfunction]
pub(super) fn notify_subscribers<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: f64,
    skip: &Obj<'py>,
) -> PyResult<Vec<Obj<'py>>> {
    let rows = db.run(
        "SELECT p.endpoint, p.p256dh, p.auth, p.digest, p.lang FROM push_subs p \
                     JOIN sessions s ON s.digest = p.digest AND s.user_id = p.user_id \
                     JOIN users u ON u.id = p.user_id \
                     WHERE p.user_id = ? AND s.expires > ? AND u.disabled = 0",
        (uid, now),
    )?;
    let mut recipients = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        if !skip.contains(row.get_item("digest")?)? {
            recipients.push(row);
        }
    }
    Ok(recipients)
}

#[pyfunction]
pub(super) fn notify_payload<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    clock: &Obj<'py>,
    content: (Obj<'py>, Obj<'py>),
    fallback: &str,
    href: &Obj<'py>,
    tag: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let payload = push_payload(
        &content.0,
        &content.1,
        row.get_item("lang")?.extract()?,
        fallback,
        href,
        tag,
    )?;
    let live=db.one("SELECT 1 FROM push_subs p JOIN sessions s ON s.digest = p.digest AND s.user_id = p.user_id \
                     JOIN users u ON u.id = p.user_id WHERE p.endpoint = ? AND p.digest = ? \
                     AND s.expires > ? AND u.disabled = 0",
                    (row.get_item("endpoint")?,row.get_item("digest")?,clock.call0()?))?;
    Ok(live.is_truthy()?.then_some(payload))
}

#[pyfunction]
pub(super) fn notify_muted<'py>(
    db: &Obj<'py>,
    uid: i64,
    kind: &str,
    now: f64,
    local: &Obj<'py>,
) -> PyResult<Bound<'py, PyFrozenSet>> {
    let rows = db.all(
        "SELECT n.digest, n.off, n.quiet_from, n.quiet_to, u.timezone FROM notify_prefs n \
                     JOIN users u ON u.id = n.user_id WHERE n.user_id = ?",
        (uid,),
    )?;
    PyFrozenSet::new(db.py(), notice_muted(&rows, kind, now, local)?)
}

#[pyfunction]
pub(super) fn notify_reminders<'py>(
    db: &Obj<'py>,
    uid: i64,
    default: i64,
    now: f64,
) -> PyResult<Bound<'py, PyDict>> {
    let rows=db.run("SELECT s.digest, COALESCE(n.remind, ?) FROM sessions s LEFT JOIN notify_prefs n ON n.digest = s.digest \
                     WHERE s.user_id = ? AND s.expires > ?",(default,uid,now))?;
    reminder_intervals(&rows)
}

#[pyfunction]
pub(super) fn notify_unread<'py>(
    db: &Obj<'py>,
    scan_ids: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(db.py())?;
    if let Some((sql, args)) = unread_scans_query(scan_ids)? {
        for row in db.run(&sql, args)?.try_iter()? {
            ids.add(row?.get_item(0)?)?;
        }
    }
    Ok(ids)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(notify_backup, m)?)?;
    m.add_function(wrap_pyfunction!(notify_device, m)?)?;
    m.add_function(wrap_pyfunction!(notify_save, m)?)?;
    m.add_function(wrap_pyfunction!(notify_language, m)?)?;
    m.add_function(wrap_pyfunction!(notify_languages, m)?)?;
    m.add_function(wrap_pyfunction!(notify_set_language, m)?)?;
    m.add_function(wrap_pyfunction!(notify_subscribe, m)?)?;
    m.add_function(wrap_pyfunction!(notify_subscribers, m)?)?;
    m.add_function(wrap_pyfunction!(notify_payload, m)?)?;
    m.add_function(wrap_pyfunction!(notify_muted, m)?)?;
    m.add_function(wrap_pyfunction!(notify_reminders, m)?)?;
    m.add_function(wrap_pyfunction!(notify_unread, m)?)?;
    Ok(())
}
