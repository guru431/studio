//! Owner-scoped profile, grants and links. MCP provenance is checked against the
//! current server settings even for attachments stored before reclassification.
use crate::account_delivery::{account_share, share_titles};
use crate::account_view::{account_access, account_computers, account_profile};
use crate::source_policy::{protected_record_sql, protected_source_sql};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
use sha2::{Digest, Sha256};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn owner_profile<'py>(
    db: &Obj<'py>,
    uid: i64,
    accents: &Obj<'py>,
    managed: bool,
) -> PyResult<Dict<'py>> {
    let user = db.one(
        "SELECT id, login, name, is_admin, theme, timezone, views, screen_lock, \
        exa_key IS NOT NULL AS exa_key, pin_hash IS NOT NULL AS pin, code_defaults, \
        screen_lock_sections, screen_lock_timeout, computer_pin_timeout, \
        password_reset, email, email_codes, memory_on, login_notice, ldap_guid IS NOT NULL AS ldap \
        FROM users WHERE id = ?",
        (uid,),
    )?;
    let subject = db
        .one(
            "SELECT subject FROM cleaner_oidc_subjects WHERE user_id = ?",
            (uid,),
        )?
        .get_item(0)?;
    let owner = crate::digests::hex(Sha256::digest(format!("recorder:{subject}")).into());
    let card = account_profile(&user, accents, managed)?;
    card.set_item("recording_owner", owner)?;
    Ok(card)
}

#[pyfunction]
pub(super) fn owner_access_rows<'py>(
    db: &Obj<'py>,
    uid: i64,
    clock: &Obj<'py>,
    registry: (Obj<'py>, Dict<'py>, Dict<'py>, Obj<'py>),
    label: &Obj<'py>,
) -> PyResult<(List<'py>, List<'py>, Vec<i64>)> {
    let (items, feeds, sections, owui) = registry;
    let members=db.all("SELECT m.agent_id, a.name AS computer, m.project, m.user_id, u.login, u.disabled, m.created, m.role, m.expires \
        FROM project_members m JOIN agents a ON a.id = m.agent_id JOIN users u ON u.id = m.user_id \
        WHERE a.user_id = ? ORDER BY a.name, m.project, u.login",(uid,))?.cast_into::<PyList>()?;
    let rows=db.run("SELECT s.id, s.chat_id, s.agent_id, a.name AS computer, s.project, s.session_id, c.title, s.label, s.created, \
        s.expires, c.deleted IS NOT NULL AS trashed, c.protected_used = 1 AS protected, \
        s.views, s.viewed, s.fails, s.item_kind, s.item_id, s.user_id FROM chat_shares s LEFT JOIN chats c ON c.id = s.chat_id \
        LEFT JOIN agents a ON a.id = s.agent_id WHERE s.user_id = ? AND (s.expires IS NULL OR s.expires > ?) \
        ORDER BY s.created DESC",(uid,clock.call0()?))?;
    let shares = PyList::empty(db.py());
    for row in rows.try_iter()? {
        let row = row?;
        let mut item = db.py().None().into_bound(db.py());
        for (sql, args) in share_titles(&row, &items, &feeds)? {
            item = db.one(&sql, args)?;
            if !item.is_none() {
                break;
            }
        }
        shares.append(account_share(&row, &item, &sections, &owui, label)?)?;
    }
    let ids = account_computers(&members, &shares)?;
    Ok((members, shares, ids))
}

#[pyfunction]
pub(super) fn owner_access_view<'py>(
    db: &Obj<'py>,
    uid: i64,
    members: &List<'py>,
    shares: &List<'py>,
    names: &Dict<'py>,
    count: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let chat = db.all(
        "SELECT p.id AS project, p.name, u.id AS user_id, u.login, u.disabled, m.role, m.expires \
        FROM chat_project_members m JOIN chat_projects p ON p.id = m.project_id \
        JOIN users u ON u.id = m.user_id WHERE p.user_id = ? ORDER BY p.name, u.login",
        (uid,),
    )?;
    let view = account_access(members, chat.cast::<PyList>()?, shares, names)?;
    view.set_item("file_links", count.call1((uid,))?)?;
    Ok(view)
}

#[pyfunction]
pub(super) fn restricted_media_rows<'py>(
    db: &Obj<'py>,
    assets: &Obj<'py>,
    closed: &Obj<'py>,
    viewer: &Obj<'py>,
    sources: &Dict<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let restricted = PySet::empty(db.py())?;
    if let Some((sql, args)) =
        crate::record_visibility::restricted_assets(assets, closed, viewer, sources)?
    {
        for row in db.run(&sql, args)?.try_iter()? {
            restricted.add(db.py().get_type::<PyTuple>().call1((row?,))?)?;
        }
    }
    Ok(restricted)
}

#[pyfunction]
fn protected_dialog<'py>(
    db: &Obj<'py>,
    uid: i64,
    identifier: &Obj<'py>,
    message_id: bool,
) -> PyResult<bool> {
    let sql = if message_id {
        "SELECT 1 FROM chats WHERE user_id = ?1 AND (id = ?2 OR id = (SELECT chat_id FROM messages WHERE id = ?2)) AND protected_used = 1"
    } else {
        "SELECT 1 FROM chats WHERE user_id = ? AND id = ? AND protected_used = 1"
    };
    Ok(!db.one(sql, (uid, identifier))?.is_none())
}

#[pyfunction]
fn protected_mark(db: &Obj<'_>, sid: Option<i64>) -> PyResult<()> {
    if sid.is_none()
        && db
            .one("SELECT 1 FROM mcp_servers WHERE protected LIMIT 1", ())?
            .is_none()
    {
        return Ok(());
    }
    db.run("UPDATE chats SET protected_used = 1, web = 0 WHERE protected_used = 0 AND (mcp_model_sid = ? OR id IN (\
        SELECT messages.chat_id FROM messages, json_each(CASE WHEN json_valid(messages.tools) THEN messages.tools END) step \
        WHERE step.type = 'object' AND json_extract(step.value, '$.kind') = 'mcp' \
        AND (json_extract(step.value, '$.sid') = ? OR (json_type(step.value, '$.sid') IS NULL \
        AND json_type(step.value, '$.tool') = 'text'))))",(sid,sid))?;
    Ok(())
}

#[pyfunction]
fn protected_source<'py>(db: &Obj<'py>, raw: &Obj<'py>) -> PyResult<bool> {
    if raw.is_none() {
        return Ok(false);
    }
    let sql = format!(
        "SELECT {} FROM (SELECT ? AS mcp_source)",
        protected_source_sql("mcp_source")
    );
    db.one(&sql, (raw,))?.get_item(0)?.is_truthy()
}

#[pyfunction]
pub(super) fn protected_record<'py>(
    db: &Obj<'py>,
    table: &str,
    uid: i64,
    record_id: &Obj<'py>,
) -> PyResult<bool> {
    let sql = format!(
        "SELECT 1 FROM {table} WHERE user_id = ? AND id = ? AND {}",
        protected_record_sql(table)
    );
    Ok(!db.one(&sql, (uid, record_id))?.is_none())
}

#[pyfunction]
fn protected_medium<'py>(
    db: &Obj<'py>,
    media: &str,
    author: &Obj<'py>,
    mid: &Obj<'py>,
) -> PyResult<bool> {
    if mid.is_none() {
        return Ok(false);
    }
    let sql = format!("SELECT 1 FROM ({media}) WHERE media_id = ? AND user_id = ? LIMIT 1");
    Ok(!db.one(&sql, (mid, author))?.is_none())
}

#[pyfunction]
fn protected_media_batch<'py>(
    db: &Obj<'py>,
    media: &str,
    uid: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<bool> {
    match ids.len()? {
        0 => Ok(false),
        1 => protected_medium(db, media, uid, &ids.get_item(0)?),
        _ => {
            let sql = format!(
                "SELECT 1 FROM ({media}) WHERE user_id=? AND media_id IN (SELECT value FROM json_each(?)) LIMIT 1"
            );
            Ok(!db
                .one(&sql, (uid, crate::agent_json::default_json(ids)?))?
                .is_none())
        }
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owner_profile, m)?)?;
    m.add_function(wrap_pyfunction!(owner_access_rows, m)?)?;
    m.add_function(wrap_pyfunction!(owner_access_view, m)?)?;
    m.add_function(wrap_pyfunction!(restricted_media_rows, m)?)?;
    m.add_function(wrap_pyfunction!(protected_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(protected_mark, m)?)?;
    m.add_function(wrap_pyfunction!(protected_source, m)?)?;
    m.add_function(wrap_pyfunction!(protected_record, m)?)?;
    m.add_function(wrap_pyfunction!(protected_medium, m)?)?;
    m.add_function(wrap_pyfunction!(protected_media_batch, m)?)?;
    Ok(())
}
