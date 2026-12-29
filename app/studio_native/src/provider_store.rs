//! Commit approved provider changes and reconcile their section defaults on the same connection.
use crate::agent_json::default_json;
use crate::connection_rules::connection_effects;
use crate::connection_state::connection_moved;
use crate::section_store::{section_legacy, settle};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn provider_insert<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    body: &Obj<'py>,
    fields: (Obj<'py>, Obj<'py>, Obj<'py>, bool),
    now: f64,
    chosen: &Obj<'py>,
    set_sections: &Obj<'py>,
) -> PyResult<i64> {
    let (name, base, encrypted, listed) = fields;
    let flag = |name: &str| -> PyResult<i32> { Ok(i32::from(body.getattr(name)?.is_truthy()?)) };
    let cid=db.run("INSERT INTO connections(user_id, name, kind, base_url, token_enc, sections, created, server_only, cleaner, s06, \
        via_cleaner, local_models) VALUES (?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?)",
        (uid,name,body.getattr("kind")?,base,encrypted,now,i32::from(listed),flag("cleaner")?,flag("s06")?,flag("via_cleaner")?,flag("local_models")?))?
        .getattr("lastrowid")?.extract::<i64>()?;
    set_sections.call1((uid, cid, chosen))?;
    Ok(cid)
}

#[pyfunction]
pub(super) fn provider_credentials<'py>(
    conn: &Obj<'py>,
    after: &Obj<'py>,
    body: &Obj<'py>,
    changes: &Bound<'py, PyDict>,
    address: (bool, bool, bool),
    encrypt: &Obj<'py>,
    admin: &Obj<'py>,
) -> PyResult<Option<bool>> {
    let (listed, same_address, kept) = address;
    let token = body.getattr("token")?;
    let supplied = body.getattr("model_fields_set")?.contains("token")? && !token.is_none();
    let (moved, same, reset_passport, reset_facts) =
        connection_effects(conn, after, listed, same_address, kept, supplied)?;
    if supplied {
        changes.set_item("token_enc", encrypt.call1((token,))?)?;
        // Never clear server_only merely because an address was removed from the allowlist.
        changes.set_item(
            "server_only",
            i32::from(after.getattr("proxied")?.is_truthy()?),
        )?;
    } else if moved {
        return Ok(None);
    }
    if moved {
        connection_moved(
            changes,
            conn,
            &body.getattr("local_models")?,
            same,
            admin.call1((conn.getattr("user_id")?,))?.is_truthy()?,
        )?;
    }
    if reset_passport {
        changes.set_item("passport", conn.py().None())?;
    }
    Ok(Some(reset_facts))
}

#[pyfunction]
pub(super) fn provider_update<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    cid: &Obj<'py>,
    changes: &Bound<'py, PyDict>,
    chosen: &Obj<'py>,
    reset_facts: bool,
    set_sections: &Obj<'py>,
) -> PyResult<()> {
    let (sql, args) = crate::record_pages::section_update("connections", changes, cid, uid)?;
    db.run(&sql, args)?;
    set_sections.call1((uid, cid, chosen))?;
    if reset_facts {
        db.run("DELETE FROM model_facts WHERE connection_id = ?", (cid,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn provider_remove<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    cid: &Obj<'py>,
    settle: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM connections WHERE id = ? AND user_id IS ?",
        (cid, uid),
    )?;
    db.run("UPDATE chats SET connection_id = NULL WHERE connection_id = ? AND (? IS NULL OR user_id = ?)",(cid,uid,uid))?;
    if !uid.is_none() {
        settle.call1((uid,))?;
    }
    Ok(())
}

fn reconcile<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    section: &str,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    if let Some(uid) = uid {
        settle(db, uid, section)?;
        section_legacy(db, Some(uid), legacy)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn provider_link<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    section: &str,
    cid: i64,
    now: &Obj<'py>,
    legacy: &Obj<'py>,
) -> PyResult<bool> {
    if !db.one("SELECT models FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = ?",
        (uid,section,cid))?.is_none() {
        return Ok(false);
    }
    db.run(
        "INSERT INTO section_links(user_id, section, connection_id, models, created) \
        VALUES (?, ?, ?, '[]', ?)",
        (uid, section, cid, now.call0()?),
    )?;
    reconcile(db, uid, section, legacy)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn provider_unlink<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    section: &str,
    cid: i64,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "DELETE FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = ?",
        (uid, section, cid),
    )?;
    reconcile(db, uid, section, legacy)
}

#[pyfunction]
pub(super) fn provider_models<'py>(
    db: &Obj<'py>,
    uid: Option<i64>,
    section: &str,
    cid: i64,
    models: &Obj<'py>,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE section_links SET models = ? WHERE user_id IS ? AND section = ? AND connection_id = ?",
        (default_json(models)?,uid,section,cid))?;
    reconcile(db, uid, section, legacy)
}

#[pyfunction]
pub(super) fn provider_default<'py>(
    db: &Obj<'py>,
    uid: i64,
    section: &str,
    cid: i64,
    model: &Obj<'py>,
    legacy: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT INTO section_defaults(user_id, section, connection_id, model) VALUES (?, ?, ?, ?) \
            ON CONFLICT(user_id, section) DO UPDATE SET connection_id = excluded.connection_id, \
            model = excluded.model",
        (uid, section, cid, model),
    )?;
    section_legacy(db, Some(uid), legacy)
}

#[pyfunction]
pub(super) fn provider_preset<'py>(
    db: &Obj<'py>,
    uid: i64,
    section: &str,
    name: &Obj<'py>,
    fields: (Obj<'py>, Obj<'py>),
    maximum: usize,
    new_id: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (params, now) = fields;
    let row = db.one(
        "SELECT id FROM presets WHERE user_id = ? AND section = ? AND name = ?",
        (uid, section, name),
    )?;
    let id = if row.is_none() {
        let count = db
            .one(
                "SELECT COUNT(*) FROM presets WHERE user_id = ? AND section = ?",
                (uid, section),
            )?
            .get_item(0)?;
        if count.ge(maximum)? {
            return Ok(None);
        }
        let id = new_id.call0()?;
        db.run("INSERT INTO presets(id, user_id, section, name, params, created) VALUES (?, ?, ?, ?, ?, ?)",(&id,uid,section,name,params,now))?;
        id
    } else {
        let id = row.get_item("id")?;
        db.run(
            "UPDATE presets SET params = ?, created = ? WHERE id = ?",
            (params, now, &id),
        )?;
        id
    };
    let rows = db.all("SELECT * FROM presets WHERE id = ?", (id,))?;
    Ok(Some(crate::tool_models::preset_items(&rows)?.get_item(0)?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(provider_insert, m)?)?;
    m.add_function(wrap_pyfunction!(provider_credentials, m)?)?;
    m.add_function(wrap_pyfunction!(provider_update, m)?)?;
    m.add_function(wrap_pyfunction!(provider_remove, m)?)?;
    m.add_function(wrap_pyfunction!(provider_link, m)?)?;
    m.add_function(wrap_pyfunction!(provider_unlink, m)?)?;
    m.add_function(wrap_pyfunction!(provider_models, m)?)?;
    m.add_function(wrap_pyfunction!(provider_default, m)?)?;
    m.add_function(wrap_pyfunction!(provider_preset, m)?)?;
    Ok(())
}
