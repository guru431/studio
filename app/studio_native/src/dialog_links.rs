//! Проверка владельца ссылки, состояния снимка и доступа к вложениям.
use crate::agent_json::json_decode;
use crate::share_views::share_card;
use crate::snapshots::original_translation;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Source<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);

#[pyfunction]
pub(super) fn dialog_expire_links<'py>(db: &Obj<'py>, now: &Obj<'py>) -> PyResult<()> {
    db.run(
        "DELETE FROM chat_shares WHERE expires IS NOT NULL AND expires <= ?",
        (now,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_disown_links<'py>(db: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM chat_shares WHERE agent_id IS NOT NULL AND user_id IS NOT (SELECT user_id FROM \
        agents WHERE id = chat_shares.agent_id)",
        (),
    )?.getattr("rowcount")?.extract()
}

#[pyfunction]
pub(super) fn dialog_owned_link<'py>(
    db: &Obj<'py>,
    uid: i64,
    source: Source<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    dialog_expire_links(db, now)?;
    let (chat, agent, project, session, engine, kind, item) = source;
    db.one(
        "SELECT * FROM chat_shares WHERE user_id = ? AND chat_id IS ? AND agent_id IS ? \
        AND project IS ? AND session_id IS ? AND engine IS ? AND item_kind IS ? AND item_id IS ?",
        (uid, chat, agent, project, session, engine, kind, item),
    )
}

#[pyfunction]
pub(super) fn dialog_published<'py>(row: &Obj<'py>, decrypt: &Obj<'py>) -> PyResult<Obj<'py>> {
    let sealed = row.get_item("sealed")?;
    let raw = if sealed.is_none() {
        row.get_item("snapshot")?
    } else {
        decrypt.call1((sealed,))?
    };
    json_decode(&raw)
}

#[pyfunction]
pub(super) fn dialog_link_card<'py>(
    row: &Obj<'py>,
    request: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
    address: &Obj<'py>,
    inventory: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    if row.is_none() {
        return Ok(obj!(py,"enabled"=>false));
    }
    let read = || -> PyResult<_> {
        let url = address.call1((request, decrypt.call1((row.get_item("token_enc")?,))?))?;
        let published = inventory.call1((dialog_published(row, decrypt)?,))?;
        Ok((url, published))
    };
    let (url, published) = match read() {
        Ok(pair) => pair,
        Err(err) if err.matches(py, invalid)? => {
            (py.None().into_bound(py), py.None().into_bound(py))
        }
        Err(err) => return Err(err),
    };
    share_card(row, &url, &published)
}

#[pyfunction]
pub(super) fn dialog_shared_media<'py>(
    db: &Obj<'py>,
    uid: i64,
    media: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if !media.is_truthy()? {
        return Ok(None);
    }
    let row = db.one(
        "SELECT id, mime, download_name FROM media WHERE id = ? AND user_id = ?",
        (media, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some(
        obj!(db.py(),"file"=>row.get_item("id")?,"name"=>row.get_item("download_name")?,"mime"=>row.get_item("mime")?),
    ))
}

#[pyfunction]
pub(super) fn dialog_shared_translation<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let source = db
        .one("SELECT source FROM translations WHERE id = ?", (id,))?
        .get_item(0)?;
    if !source.is_none() {
        return Ok(source);
    }
    let parts = db.run(
        "SELECT source, sep FROM translation_parts WHERE translation_id = ? ORDER BY n",
        (id,),
    )?;
    Ok(original_translation(&parts)?
        .into_pyobject(db.py())?
        .into_any())
}

#[pyfunction]
pub(super) fn dialog_public_link<'py>(
    db: &Obj<'py>,
    live: &str,
    hash: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let sql = format!(
        "SELECT s.* FROM chat_shares s JOIN users u ON u.id = s.user_id \
        WHERE s.token_hash = ? AND u.disabled = 0 AND (s.expires IS NULL OR s.expires > ?){live}"
    );
    db.one(&sql, (hash, now))
}

#[pyfunction]
pub(super) fn dialog_snapshot_has_file<'py>(
    db: &Obj<'py>,
    mid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM media WHERE id = ? AND user_id = ?",
        (mid, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_revoke_chat_link<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "DELETE FROM chat_shares WHERE chat_id = ? AND user_id = ?",
        (chat, uid),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_revoke_link<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<()> {
    db.run("DELETE FROM chat_shares WHERE id = ?", (id,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_revoke_item_link<'py>(
    db: &Obj<'py>,
    kind: &Obj<'py>,
    item: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "DELETE FROM chat_shares WHERE item_kind = ? AND item_id = ? AND user_id = ?",
        (kind, item, uid),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_visitor_file<'py>(
    db: &Obj<'py>,
    share: &Obj<'py>,
    file: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT m.* FROM chat_share_files f JOIN media m ON m.id = f.media_id WHERE f.share_id = ? \
        AND m.id = ? AND m.user_id = ?",
        (share, file, uid),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_expire_links, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_disown_links, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_owned_link, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_published, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_link_card, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_shared_media, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_shared_translation, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_public_link, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_snapshot_has_file, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_revoke_chat_link, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_revoke_link, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_revoke_item_link, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_visitor_file, m)?)?;
    Ok(())
}
