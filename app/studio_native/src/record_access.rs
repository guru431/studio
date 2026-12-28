//! Область видимости файлов и запросы с ограничением по владельцу.
use crate::agent_json::json_decode;
use crate::history_queries::lock_expired;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Query<'py> = (String, Bound<'py, PyTuple>);
type Sources = Vec<(String, Vec<String>)>;

#[pyfunction]
pub(super) fn media_scope_query<'py>(
    owner: &Value<'py>,
    mid: &Value<'py>,
    sources: &Dict<'py>,
) -> PyResult<Query<'py>> {
    // Одинаковая пара (учётка, файл) во всех ветвях. EXISTS останавливается на первой ссылке.
    let mut sql = String::from(
        "SELECT j.section FROM mcp_section_files f JOIN mcp_section_jobs j ON j.id = f.job_id \
        WHERE f.user_id = ?1 AND f.media_id = ?2 \
        UNION SELECT section FROM mcp_gallery_trash WHERE user_id = ?1 AND ?2 IN (media_id, source_media_id)",
    );
    for table in ["chat_project_files", "project_file_trash"] {
        sql += &format!(
            " UNION SELECT source_section FROM {table} WHERE user_id = ?1 AND media_id = ?2 AND source_section IS NOT NULL"
        );
    }
    let mut args = vec![owner.clone(), mid.clone()];
    for (section, tables) in sources {
        let mut parts = vec![];
        for (table, cols) in tables.extract::<Sources>()? {
            let filter = cols
                .iter()
                .map(|col| format!("{col} = ?2"))
                .collect::<Vec<_>>()
                .join(" OR ");
            parts.push(format!(
                "EXISTS (SELECT 1 FROM {table} WHERE user_id = ?1 AND ({filter}))"
            ));
        }
        if !parts.is_empty() {
            args.push(section);
            sql += &format!(" UNION SELECT ?{} WHERE {}", args.len(), parts.join(" OR "));
        }
    }
    Ok((sql, PyTuple::new(owner.py(), args)?))
}

#[pyfunction]
pub(super) fn restricted_query(closed: &Value<'_>, sources: &Dict<'_>) -> PyResult<String> {
    let mut sql = String::from(
        "WITH wanted(uid, mid) AS (SELECT value ->> 0, value ->> 1 FROM json_each(:assets)), closed(section) AS \
        (SELECT value FROM json_each(:closed)), locked_scans AS ( SELECT s.id, s.user_id, s.source_media_id FROM \
        scans s WHERE s.user_id IN (SELECT uid FROM wanted) AND ('ocr' IN closed OR ('chat' IN closed AND s.origin \
        = 'chat') OR ('translate' IN closed AND EXISTS (SELECT 1 FROM translations t WHERE t.user_id = s.user_id \
        AND t.scan_id = s.id)))) SELECT w.* FROM wanted w JOIN chat_project_files f ON f.user_id = w.uid AND \
        f.media_id = w.mid WHERE f.source_section IN closed UNION SELECT w.* FROM wanted w JOIN project_file_trash \
        f ON f.user_id = w.uid AND f.media_id = w.mid WHERE f.source_section IN closed UNION SELECT w.* FROM \
        wanted w JOIN mcp_section_files f ON f.user_id = w.uid AND f.media_id = w.mid JOIN mcp_section_jobs j ON \
        j.id = f.job_id WHERE j.section IN closed UNION SELECT w.* FROM wanted w JOIN mcp_gallery_trash g ON \
        g.user_id = w.uid AND w.mid IN (g.media_id, g.source_media_id) WHERE g.section IN closed UNION SELECT w.* \
        FROM wanted w JOIN locked_scans s ON s.user_id = w.uid AND s.source_media_id = w.mid UNION SELECT w.* FROM \
        wanted w JOIN scan_pages p ON p.media_id = w.mid AND p.user_id = w.uid JOIN locked_scans s ON s.id = \
        p.scan_id AND s.user_id = w.uid UNION SELECT w.* FROM wanted w JOIN chat_share_files f ON f.media_id = \
        w.mid JOIN chat_shares s ON s.id = f.share_id AND s.user_id = w.uid WHERE (s.item_kind = 'scans' AND \
        s.item_id IN (SELECT id FROM locked_scans WHERE user_id = w.uid)) OR s.item_kind IN (SELECT value FROM \
        json_each(:item_kinds)) OR (COALESCE(s.item_kind, '') = '' AND CASE WHEN COALESCE(s.chat_id, '') != '' \
        THEN 'chat' ELSE 'code' END IN closed)",
    );
    for section in closed.try_iter()? {
        if let Some(tables) = sources.get_item(section?)? {
            for (table, cols) in tables.extract::<Sources>()? {
                let keys = cols
                    .iter()
                    .map(|col| format!("r.{col}"))
                    .collect::<Vec<_>>()
                    .join(", ");
                sql += &format!(
                    " UNION SELECT w.* FROM wanted w JOIN {table} r ON r.user_id = w.uid AND w.mid IN ({keys})"
                );
            }
        }
    }
    Ok(sql)
}

fn selected(values: &Value<'_>, name: &Value<'_>) -> PyResult<bool> {
    Ok(values.contains("*")? || name.eq("security")? || values.contains(name)?)
}

#[pyfunction]
pub(super) fn section_protected(row: &Value<'_>, name: &Value<'_>) -> PyResult<bool> {
    selected(&json_decode(&row.get_item("screen_lock_sections")?)?, name)
}

#[pyfunction]
pub(super) fn stream_session(
    row: &Value<'_>,
    uid: &Value<'_>,
    now: f64,
    grace: f64,
    sections: &Value<'_>,
) -> PyResult<bool> {
    if !row.is_truthy()?
        || !row.get_item("user_id")?.eq(uid)?
        || row.get_item("disabled")?.is_truthy()?
        || row.get_item("expires")?.le(now)?
    {
        return Ok(false);
    }
    if !lock_expired(row, now, grace)? {
        return Ok(true);
    }
    if sections.is_none() {
        return Ok(false);
    }
    let values = json_decode(&row.get_item("screen_lock_sections")?)?;
    for name in sections.try_iter()? {
        if selected(&values, &name?)? {
            return Ok(false);
        }
    }
    Ok(true)
}

fn scope(shared: bool) -> &'static str {
    if shared {
        "(user_id IS ? OR user_id IS NULL)"
    } else {
        "user_id IS ?"
    }
}

#[pyfunction]
pub(super) fn section_rows<'py>(
    owner: &Value<'py>,
    section: &Value<'py>,
    shared: bool,
    clause: &str,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Query<'py>> {
    let sql = format!(
        "SELECT connection_id, models FROM section_links WHERE {} AND section = ? AND {clause} \
        ORDER BY user_id IS NULL, created, rowid",
        scope(shared)
    );
    let mut values = vec![owner.clone(), section.clone()];
    values.extend(args.iter());
    Ok((sql, PyTuple::new(owner.py(), values)?))
}

#[pyfunction]
pub(super) fn connection_rows<'py>(
    cols: &str,
    owner: &Value<'py>,
    single: bool,
    cid: &Value<'py>,
    own: bool,
    clause: &str,
    args: &Bound<'py, PyTuple>,
) -> PyResult<Query<'py>> {
    let mut values = vec![];
    let sql = if single {
        values.push(cid.clone());
        format!(
            "SELECT {cols} FROM connections WHERE id = ? AND {}{clause}",
            scope(!own)
        )
    } else {
        format!(
            "SELECT {cols} FROM connections WHERE {}{clause} ORDER BY user_id IS NULL, id",
            scope(true)
        )
    };
    values.push(owner.clone());
    values.extend(args.iter());
    Ok((sql, PyTuple::new(owner.py(), values)?))
}

#[pyfunction]
pub(super) fn event_page<'py>(
    owner: &Value<'py>,
    maximum: &Value<'py>,
    before: &Value<'py>,
    agent: Option<(String, Bound<'py, PyTuple>)>,
) -> PyResult<Query<'py>> {
    let mut args = vec![owner.clone()];
    let (table, cols, filter) = if let Some((filter, params)) = agent {
        args.extend(params.iter());
        ("agent_events", "agent_id, agent_name, device, ip", filter)
    } else {
        let filter = if before.is_none() {
            ""
        } else {
            args.push(before.clone());
            " AND id < ?"
        };
        (
            "security_events",
            "detail, device, session, ip, count, first",
            filter.to_owned(),
        )
    };
    args.push(maximum.clone());
    Ok((
        format!(
            "SELECT id, created, kind, {cols} FROM {table} WHERE user_id = ?{filter} ORDER BY id DESC LIMIT ?"
        ),
        PyTuple::new(owner.py(), args)?,
    ))
}

#[pyfunction]
pub(super) fn event_prune<'py>(
    owner: &Value<'py>,
    noisy: &Value<'py>,
    maximum: &Value<'py>,
) -> PyResult<Query<'py>> {
    let py = owner.py();
    let mut kinds = noisy
        .try_iter()?
        .map(|k| k?.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    kinds.sort();
    let marks = crate::history_queries::marks(kinds.len(), ", ");
    let mut args = vec![owner.clone()];
    for k in kinds {
        args.push(k.into_pyobject(py)?.into_any());
    }
    args.extend_from_within(..);
    args.push(maximum.clone());
    Ok((
        format!(
            "DELETE FROM security_events WHERE user_id = ? AND kind IN ({marks}) AND id <= (SELECT id \
        FROM security_events WHERE user_id = ? AND kind IN ({marks}) ORDER BY id DESC LIMIT 1 OFFSET ?)"
        ),
        PyTuple::new(py, args)?,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_scope_query, m)?)?;
    m.add_function(wrap_pyfunction!(restricted_query, m)?)?;
    m.add_function(wrap_pyfunction!(stream_session, m)?)?;
    m.add_function(wrap_pyfunction!(section_protected, m)?)?;
    m.add_function(wrap_pyfunction!(section_rows, m)?)?;
    m.add_function(wrap_pyfunction!(connection_rows, m)?)?;
    m.add_function(wrap_pyfunction!(event_page, m)?)?;
    m.add_function(wrap_pyfunction!(event_prune, m)?)?;
    Ok(())
}
