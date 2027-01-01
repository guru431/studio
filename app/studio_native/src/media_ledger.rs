//! Учёт медиа, сохранение путей перед удалением, личные файлы и ссылки.
use crate::agent_json::default_json;
use crate::bounded_body::media_selected;
use crate::dialog_queries::studio_files_query;
use crate::media_inventory::{media_archive_rows, media_pending, media_purged, media_unknown};
use crate::media_records::{media_orphan_batch, media_purge_values, media_waiting_filter};
use crate::media_stream::media_purge_query;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashSet;

type List<'py> = Bound<'py, PyList>;
type Fields<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Registry<'py> = (Bound<'py, PyDict>, HashSet<(String, String)>);
const QUEUE: &str =
    "INSERT OR IGNORE INTO purge(media_id, user_id, rel_path, queued) VALUES (?, ?, ?, ?)";

#[pyfunction]
pub(super) fn media_assign(
    db: &Obj<'_>,
    mid: &Obj<'_>,
    uid: &Obj<'_>,
    rel: &Obj<'_>,
    record: Fields<'_>,
    created: &Obj<'_>,
) -> PyResult<()> {
    let (mime, size, thumb, name) = record;
    db.run(
        "INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created) \
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            mid,
            uid,
            rel,
            mime,
            size,
            u8::from(thumb.is_truthy()?),
            name,
            created,
        ),
    )?;
    db.run("DELETE FROM purge WHERE media_id = ?", (mid,))?;
    Ok(())
}

#[pyfunction]
fn media_queue_files(db: &Obj<'_>, uid: &Obj<'_>, rows: &Obj<'_>, now: &Obj<'_>) -> PyResult<()> {
    db.batch(QUEUE, media_purge_values(uid, rows, now)?)
}

#[pyfunction]
pub(super) fn media_mark_removed(
    db: &Obj<'_>,
    rows: &Obj<'_>,
    missed: &Obj<'_>,
) -> PyResult<usize> {
    let (removed, failed) = media_purged(rows, missed)?;
    db.batch("DELETE FROM purge WHERE media_id = ?", removed)?;
    db.batch(
        "UPDATE purge SET tries = tries + 1 WHERE media_id = ?",
        &failed,
    )?;
    Ok(failed.len())
}

#[pyfunction]
pub(super) fn media_batch_paths<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    saving: &Obj<'py>,
) -> PyResult<List<'py>> {
    let (sql, args) = media_purge_query(uid)?;
    media_pending(&db.run(sql, args)?, saving)
}

#[pyfunction]
fn media_count_waiting<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    saving: &Obj<'py>,
) -> PyResult<(usize, Obj<'py>)> {
    let (filter, args) = media_waiting_filter(uid, saving)?;
    let row = db.one(
        &format!("SELECT COUNT(*), MIN(queued) FROM purge {filter}"),
        args,
    )?;
    Ok((row.get_item(0)?.extract()?, row.get_item(1)?))
}

#[pyfunction]
pub(super) fn media_sweep<'py>(
    db: &Obj<'py>,
    version: i64,
    registry: Registry<'py>,
    selection: &str,
    saving: &Obj<'py>,
    now: &Obj<'py>,
    limits: (i64, usize),
) -> PyResult<(Option<List<'py>>, usize)> {
    let (age, limit) = limits;
    let columns = db.run(
        "SELECT m.name, p.name FROM sqlite_master m JOIN pragma_table_info(m.name) p \
        WHERE m.type = 'table' AND p.name LIKE '%media\\_id' ESCAPE '\\'",
        (),
    )?;
    let unknown = media_unknown(&columns, &registry.0, registry.1)?;
    // При откате неизвестная таблица может удерживать файл, который прежний код считает бесхозным.
    let rows = if unknown.is_empty()
        && db
            .one("PRAGMA user_version", ())?
            .get_item(0)?
            .le(version)?
    {
        let candidates = db.run(selection, (now.call0()?.sub(age)?, limit))?;
        let (queued, ids, rows) = media_orphan_batch(&candidates, saving, now)?;
        db.batch(QUEUE, queued)?;
        db.batch("DELETE FROM media WHERE id = ?", ids)?;
        Some(rows)
    } else {
        None
    };
    let stats = obj!(db.py(),"at"=>now.call0()?,"found"=>rows.as_ref().map(|r|r.len()));
    db.run(
        "INSERT OR REPLACE INTO settings(key, value) VALUES ('orphans', ?)",
        (default_json(&stats)?,),
    )?;
    Ok((rows, unknown.len()))
}

#[pyfunction]
pub(super) fn media_detach<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    mid: &Obj<'py>,
    attempt: &Obj<'py>,
    referenced: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<List<'py>>> {
    let row = db.one(
        "SELECT id, rel_path FROM media WHERE id = ? AND user_id = ?",
        (mid, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    if !attempt.is_none() {
        db.run("DELETE FROM videos WHERE id=? AND user_id=? AND gateway_id IS NULL AND state IN ('queued','in_progress')",(attempt,uid))?;
        if referenced.call1((uid, mid))?.is_truthy()? {
            return Ok(None);
        }
    }
    let rows = PyList::new(db.py(), [(row.get_item("id")?, row.get_item("rel_path")?)])?;
    media_queue_files(db, uid, &rows, now)?;
    db.run("DELETE FROM media WHERE id = ? AND user_id = ?", (mid, uid))?;
    Ok(Some(rows))
}

#[pyfunction]
fn media_archive_selection<'py>(db: &Obj<'py>, uid: i64, ids: &Obj<'py>) -> PyResult<List<'py>> {
    let (sql, args) = media_selected(uid, ids)?;
    media_archive_rows(&db.run(&sql, args)?, ids)
}

#[pyfunction]
pub(super) fn studio_file_rows<'py>(
    db: &Obj<'py>,
    template: &Obj<'py>,
    order: (String, String, String),
    uid: &Obj<'py>,
    limit: &Obj<'py>,
    filters: Fields<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (mid, after, _, _) = &filters;
    let cursor = if after.is_truthy()? && !mid.is_truthy()? {
        let row = db.one(
            &format!(
                "SELECT {} FROM media m WHERE m.user_id = ? AND m.id = ?",
                order.0
            ),
            (uid, after),
        )?;
        if row.is_none() {
            return Ok(None);
        }
        row
    } else {
        db.py().None().into_bound(db.py())
    };
    let (sql, args) = studio_files_query(template, order, uid, limit, filters, &cursor)?;
    Ok(Some(db.all(sql.extract()?, args)?))
}

fn expire_links(db: &Obj<'_>, now: &Obj<'_>) -> PyResult<()> {
    db.run("DELETE FROM file_links WHERE expires <= ?", (now,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn file_link_quota(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    now: &Obj<'_>,
    maximum: usize,
) -> PyResult<bool> {
    expire_links(db, now)?;
    db.one(
        "SELECT COUNT(*) FROM file_links WHERE user_id = ? AND revoked IS NULL",
        (uid,),
    )?
    .get_item(0)?
    .lt(maximum)
}

#[pyfunction]
pub(super) fn file_link_list<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    expire_links(db, now)?;
    db.all(
        "SELECT l.*, s.name AS server FROM file_links l JOIN mcp_servers s ON s.id = l.server_id \
        WHERE l.user_id = ? AND l.revoked IS NULL ORDER BY l.created DESC",
        (uid,),
    )
}

#[pyfunction]
pub(super) fn file_link_revocation(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    lid: &Obj<'_>,
    now: &Obj<'_>,
) -> PyResult<bool> {
    let done = db
        .run(
            "UPDATE file_links SET revoked = ? WHERE id = ? AND user_id = ? AND revoked IS NULL \
        AND expires > ?",
            (now.call0()?, lid, uid, now.call0()?),
        )?
        .getattr("rowcount")?
        .is_truthy()?;
    Ok(done
        || db
            .run(
                "DELETE FROM project_links WHERE id=? AND user_id=?",
                (lid, uid),
            )?
            .getattr("rowcount")?
            .is_truthy()?)
}

#[pyfunction]
pub(super) fn file_link_find<'py>(
    db: &Obj<'py>,
    token: bool,
    value: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let key = if token { "l.token_hash" } else { "l.id" };
    db.one(
        &format!(
            "SELECT l.* FROM file_links l JOIN users u ON u.id = l.user_id WHERE {key} = ? \
        AND l.content_digest IS NOT NULL AND l.revoked IS NULL AND l.expires > ? AND u.disabled = 0"
        ),
        (value, now),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_assign, m)?)?;
    m.add_function(wrap_pyfunction!(media_queue_files, m)?)?;
    m.add_function(wrap_pyfunction!(media_mark_removed, m)?)?;
    m.add_function(wrap_pyfunction!(media_batch_paths, m)?)?;
    m.add_function(wrap_pyfunction!(media_count_waiting, m)?)?;
    m.add_function(wrap_pyfunction!(media_sweep, m)?)?;
    m.add_function(wrap_pyfunction!(media_detach, m)?)?;
    m.add_function(wrap_pyfunction!(media_archive_selection, m)?)?;
    m.add_function(wrap_pyfunction!(studio_file_rows, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_quota, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_list, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_revocation, m)?)?;
    m.add_function(wrap_pyfunction!(file_link_find, m)?)?;
    Ok(())
}
