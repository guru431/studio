//! Группы корзины, блокировки связанных записей и расчёт занятого места.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::default_json;
use crate::history_queries::hidden_records;
use std::collections::HashSet;
type Query<'py> = (String, Tuple<'py>);

#[pyfunction]
pub(super) fn recycle_exclusions(kind: &Value<'_>, column: &str) -> PyResult<String> {
    let part = kind.getattr("part")?;
    if !part.is_truthy()? {
        return Ok(String::new());
    }
    Ok(format!(
        " AND {column} NOT IN (SELECT id FROM {} WHERE {part})",
        kind.getattr("table")?
    ))
}

#[pyfunction]
pub(super) fn recycle_group<'py>(
    kind: &Value<'py>,
    uid: i64,
    item_id: &Value<'py>,
    live: &str,
) -> PyResult<Query<'py>> {
    let table = kind.getattr("table")?;
    let group = kind.getattr("group")?;
    let alone = recycle_exclusions(kind, "id")?;
    let filter = format!(" WHERE id = ?1 AND user_id = ?2 AND deleted IS NOT NULL{live}{alone}");
    // Для записи без группы выбирается только она сама. Общий NULL не объединяет независимые записи.
    let sql = if group.is_truthy()? {
        format!(
            "WITH chosen AS (SELECT id, deleted, {group} FROM {table}{filter}) \
            SELECT t.id FROM {table} t JOIN chosen c ON t.user_id = ?2 AND t.deleted = c.deleted \
            AND (t.{group} = c.{group} OR (c.{group} IS NULL AND t.id = c.id))"
        )
    } else {
        format!("SELECT id FROM {table}{filter}")
    };
    Ok((sql, (item_id, uid).into_pyobject(item_id.py())?))
}

#[pyfunction]
pub(super) fn recycle_locked<'py>(
    kind: &Value<'py>,
    uid: i64,
    hidden: &Value<'py>,
) -> PyResult<Query<'py>> {
    let table = kind.getattr("table")?;
    if matches!(table.extract::<&str>()?, "scans" | "translations") {
        let (sub, args) = hidden_records(uid, hidden, table.eq("translations")?)?;
        if !sub.is_empty() {
            return Ok((format!(" AND id NOT IN ({sub})"), args));
        }
    }
    Ok((String::new(), PyTuple::empty(kind.py())))
}

#[pyfunction]
pub(super) fn recycle_candidates(kind: &Value<'_>, uid: i64) -> PyResult<(String, (i64,))> {
    let group = kind.getattr("group")?;
    let extra = if group.is_truthy()? {
        format!(", {group}")
    } else {
        String::new()
    };
    Ok((
        format!(
            "SELECT id, deleted{extra} FROM {} WHERE user_id = ? AND deleted IS NOT NULL{}",
            kind.getattr("table")?,
            recycle_exclusions(kind, "id")?
        ),
        (uid,),
    ))
}

#[pyfunction]
pub(super) fn recycle_expired(kind: &Value<'_>, edge: f64) -> PyResult<((String, (f64,)), String)> {
    let table = kind.getattr("table")?;
    let suffix = format!(
        "deleted IS NOT NULL AND deleted < ?{}",
        recycle_exclusions(kind, "id")?
    );
    Ok((
        (
            format!("SELECT id, user_id FROM {table} WHERE {suffix}"),
            (edge,),
        ),
        format!("SELECT 1 FROM {table} WHERE id = ? AND {suffix}"),
    ))
}

#[pyfunction]
pub(super) fn recycle_restore<'py>(
    kind: &Value<'py>,
    uid: i64,
    ids: &Value<'py>,
) -> PyResult<Query<'py>> {
    Ok((
        format!(
            "UPDATE {} SET deleted = NULL WHERE user_id = ? AND id IN (SELECT value FROM json_each(?))",
            kind.getattr("table")?
        ),
        (uid, default_json(ids)?).into_pyobject(kind.py())?,
    ))
}

#[pyfunction]
pub(super) fn failed_counts(failed: &Dict<'_>, uid: i64) -> (String, (i64,)) {
    let queries = failed
        .iter()
        .map(|(table, filter)| {
            format!(
                "SELECT COUNT(*) FROM {table} WHERE user_id = ?1 AND deleted IS NULL AND {filter}"
            )
        })
        .collect::<Vec<_>>();
    (queries.join(" UNION ALL "), (uid,))
}

#[pyfunction]
pub(super) fn failed_writes(
    sections: Vec<String>,
    tables: &Value<'_>,
    failed: &Value<'_>,
    uid: i64,
    now: f64,
) -> PyResult<Vec<(String, (f64, i64))>> {
    let mut seen = HashSet::new();
    let mut writes = Vec::new();
    for section in sections {
        if seen.insert(section.clone()) {
            let table = tables.get_item(section)?;
            let filter = failed.get_item(&table)?;
            writes.push((format!("UPDATE {table} SET deleted = ? WHERE user_id = ? AND deleted IS NULL AND {filter}"),(now,uid)));
        }
    }
    Ok(writes)
}

type GallerySpace = (&'static str, String, (i64, usize));
#[pyfunction]
pub(super) fn gallery_space(
    photos: &str,
    videos: &str,
    hidden: &Value<'_>,
    uid: i64,
    limit: usize,
) -> PyResult<Vec<GallerySpace>> {
    let mut queries = Vec::new();
    for (name, section, source, keys) in [
        (
            "mcp_photo",
            "photo",
            photos,
            "json_extract(t.photo, '$.source_media_id'), json_extract(t.photo, '$.mask_media_id')",
        ),
        ("mcp_video", "video", videos, "t.source_media_id"),
    ] {
        if !hidden.contains(section)? {
            let sql = format!(
                "SELECT t.id, t.prompt, SUM(m.size) AS bytes FROM ({source}) t JOIN media m \
                ON m.user_id = t.user_id AND m.id IN (t.media_id, {keys}) \
                WHERE t.user_id = ? AND t.media_id IS NOT NULL GROUP BY t.id ORDER BY bytes DESC LIMIT ?"
            );
            queries.push((name, sql, (uid, limit)));
        }
    }
    Ok(queries)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(recycle_exclusions, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_group, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_locked, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_expired, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_restore, m)?)?;
    m.add_function(wrap_pyfunction!(failed_counts, m)?)?;
    m.add_function(wrap_pyfunction!(failed_writes, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_space, m)?)?;
    Ok(())
}
