//! Session activity and visibility. WebAuthn and password checks remain on the server.
use crate::agent_json::{default_json, json_decode};
use crate::history_queries::lock_expired;
use crate::record_access::{media_scope_query, section_protected, stream_session};
use crate::record_visibility::{scan_origins, scope_scans};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn screen_snapshot<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    session: &Obj<'py>,
    clock: &Obj<'py>,
    section: &Obj<'py>,
    params: (f64, Obj<'py>, i64),
) -> PyResult<Option<Dict<'py>>> {
    let (grace, csrf, limit) = params;
    let row = db.one(
        "SELECT pin_hash IS NOT NULL AS pin, pin_fails FROM users WHERE id = ?",
        (uid,),
    )?;
    let policy = session.call1((digest,))?;
    if policy.is_none() || row.is_none() {
        return Ok(None);
    }
    let locked = lock_expired(&policy, clock.call0()?.extract()?, grace)?
        && section_protected(&policy, section)?;
    let selected = json_decode(&policy.get_item("screen_lock_sections")?)?;
    let keys = !db
        .one("SELECT 1 FROM passkeys WHERE user_id = ? LIMIT 1", (uid,))?
        .is_none();
    Ok(Some(crate::session_state::screen_state(
        &row, &policy, &selected, locked, keys, &csrf, limit,
    )?))
}

#[pyfunction]
pub(super) fn screen_alive<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    now: f64,
    row: &Obj<'py>,
    body: &Obj<'py>,
    grace: f64,
) -> PyResult<Dict<'py>> {
    let expired = lock_expired(row, now, grace)?;
    let locked = expired && section_protected(row, &body.getattr("section")?)?;
    if !expired && body.getattr("active")?.is_truthy()? {
        db.run(
            "UPDATE sessions SET seen = ?, active = COALESCE(?, active) WHERE digest = ?",
            (now, now, digest),
        )?;
    }
    if !locked {
        db.run(
            "UPDATE sessions SET present = ? WHERE digest = ?",
            (now, digest),
        )?;
        if body.getattr("interacted")?.is_truthy()? {
            crate::session_store::mark_activity(db, uid, now)?;
        }
    }
    Ok(obj!(db.py(),"locked"=>locked,"expired"=>expired))
}

#[pyfunction]
pub(super) fn screen_change<'py>(
    db: &Obj<'py>,
    uid: i64,
    current: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<(Dict<'py>, Option<&'static str>)> {
    let enabled = body.getattr("enabled")?.is_truthy()?;
    let mut sections = body.getattr("sections")?;
    if sections.is_none() {
        sections = json_decode(&current.get_item("screen_lock_sections")?)?;
    }
    let mut timeout = body.getattr("timeout")?;
    if timeout.is_none() {
        timeout = current.get_item("screen_lock_timeout")?;
    }
    db.run("UPDATE users SET screen_lock = ?, screen_lock_sections = ?, screen_lock_timeout = ? WHERE id = ?",
           (i32::from(enabled),default_json(&sections)?,&timeout,uid))?;
    let event = if enabled != current.get_item("screen_lock")?.is_truthy()? {
        Some(if enabled {
            "screen_lock_on"
        } else {
            "screen_lock_off"
        })
    } else if enabled
        && (sections.ne(json_decode(&current.get_item("screen_lock_sections")?)?)?
            || timeout.ne(current.get_item("screen_lock_timeout")?)?)
    {
        Some("screen_lock_change")
    } else {
        None
    };
    Ok((
        obj!(db.py(),"screen_lock"=>enabled,"screen_lock_sections"=>sections,"screen_lock_timeout"=>timeout),
        event,
    ))
}

#[pyfunction]
pub(super) fn screen_pin_attempt<'py>(
    db: &Obj<'py>,
    uid: i64,
    maximum: i64,
) -> PyResult<(Option<i64>, Option<Obj<'py>>)> {
    let rows = db.all(
        "UPDATE users SET pin_fails = pin_fails + 1 \
        WHERE id = ? AND pin_hash IS NOT NULL AND pin_fails < ? RETURNING pin_fails, pin_hash",
        (uid, maximum),
    )?;
    if rows.is_truthy()? {
        let row = rows.get_item(0)?;
        return Ok((
            Some(row.get_item("pin_fails")?.extract()?),
            Some(row.get_item("pin_hash")?),
        ));
    }
    let row = db.one("SELECT pin_hash FROM users WHERE id = ?", (uid,))?;
    if row.is_none() || row.get_item("pin_hash")?.is_none() {
        Ok((None, None))
    } else {
        Ok((Some(maximum), None))
    }
}

#[pyfunction]
pub(super) fn screen_descriptors<'py>(
    db: &Obj<'py>,
    uid: i64,
    rp: &Obj<'py>,
    descriptor: &Obj<'py>,
    decode: &Obj<'py>,
    transport: &Obj<'py>,
) -> PyResult<Vec<Obj<'py>>> {
    let rows = db.run(
        "SELECT id, transports FROM passkeys WHERE user_id = ? \
                     AND (? IS NULL OR login_rp_id = ?) ORDER BY created",
        (uid, rp, rp),
    )?;
    let mut out = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let id = decode.call1((row.get_item("id")?,))?;
        let transports = PyList::empty(db.py());
        for item in json_decode(&row.get_item("transports")?)?.try_iter()? {
            transports.append(transport.call1((item?,))?)?;
        }
        let kwargs = obj!(db.py(),"id"=>id,"transports"=>transports);
        out.push(descriptor.call((), Some(&kwargs))?);
    }
    Ok(out)
}

#[pyfunction]
fn screen_passkeys<'py>(db: &Obj<'py>, uid: i64, handle: &Obj<'py>) -> PyResult<Dict<'py>> {
    let rows=db.run("SELECT id, name, created, used, login_rp_id FROM passkeys WHERE user_id = ? ORDER BY created DESC",(uid,))?;
    let items = PyList::empty(db.py());
    for row in rows.try_iter()? {
        let row = row?;
        items.append(obj!(db.py(),"id"=>handle.call1((row.get_item("id")?,))?,"name"=>row.get_item("name")?,
            "created"=>row.get_item("created")?,"used"=>row.get_item("used")?,"sign_in_host"=>row.get_item("login_rp_id")?))?;
    }
    Ok(obj!(db.py(),"items"=>items))
}

#[pyfunction]
pub(super) fn screen_remove_key<'py>(
    db: &Obj<'py>,
    uid: i64,
    key_id: &Obj<'py>,
    handle: &Obj<'py>,
) -> PyResult<bool> {
    for row in db
        .all("SELECT id FROM passkeys WHERE user_id = ?", (uid,))?
        .try_iter()?
    {
        let id = row?.get_item("id")?;
        if handle.call1((&id,))?.eq(key_id)? {
            db.run(
                "DELETE FROM passkeys WHERE id = ? AND user_id = ?",
                (id, uid),
            )?;
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn screen_media_sections<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    media_id: &Obj<'py>,
    sources: &Dict<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let (sql, args) = media_scope_query(uid, media_id, sources)?;
    let found = PySet::empty(db.py())?;
    for row in db.run(&sql, args)?.try_iter()? {
        found.add(row?.get_item(0)?)?;
    }
    let shares=db.all("SELECT s.chat_id, s.item_kind, s.item_id FROM chat_share_files f \
                       JOIN chat_shares s ON s.id = f.share_id WHERE s.user_id = ? AND f.media_id = ?",(uid,media_id))?;
    let (related, scans) = crate::screen::shared_media_scope(shares.cast::<PyList>()?, sources)?;
    let (sql, args) = scope_scans(uid.extract()?, media_id, scans.as_any())?;
    let origins = scan_origins(&db.run(&sql, args)?)?;
    found.call_method1("update", (related, origins))?;
    Ok(found)
}

#[pyfunction]
pub(super) fn screen_stream<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    uid: &Obj<'py>,
    now: f64,
    grace: f64,
    sections: &Obj<'py>,
    chat_id: &Obj<'py>,
) -> PyResult<bool> {
    if !stream_session(row, uid, now, grace, sections)? {
        return Ok(false);
    }
    Ok(chat_id.is_none() || !db.one("SELECT 1 FROM chats WHERE id=? AND user_id=? AND protected_used=0 AND deleted IS NULL",
        (chat_id,uid))?.is_none())
}
#[pyfunction]
pub(super) fn screen_unlock<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    now: f64,
) -> PyResult<()> {
    db.run(
        "UPDATE sessions SET seen = ?1, active = ?1, present = ?1 WHERE digest = ?2",
        (now, digest),
    )?;
    crate::session_store::mark_activity(db, uid, now)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(screen_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(screen_alive, m)?)?;
    m.add_function(wrap_pyfunction!(screen_change, m)?)?;
    m.add_function(wrap_pyfunction!(screen_pin_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(screen_descriptors, m)?)?;
    m.add_function(wrap_pyfunction!(screen_passkeys, m)?)?;
    m.add_function(wrap_pyfunction!(screen_remove_key, m)?)?;
    m.add_function(wrap_pyfunction!(screen_media_sections, m)?)?;
    m.add_function(wrap_pyfunction!(screen_stream, m)?)?;
    m.add_function(wrap_pyfunction!(screen_unlock, m)?)?;
    Ok(())
}
