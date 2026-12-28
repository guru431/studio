//! Изменения очереди и содержимого сканов и переводов. Транзакцией управляет вызывающая сторона.
use crate::agent_json::{default_json, json_decode, json_encode};
use crate::scan_jobs::scan_rows;
use crate::translation_jobs::{translation_name, translation_rows};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Query<'py> = (&'static str, Bound<'py, PyList>);
type Changes<'py> = (Query<'py>, Query<'py>);

macro_rules! params {
    ($py:expr, $($arg:expr),+ $(,)?) => {{
        let args = PyList::empty($py);
        $(args.append($arg)?;)+
        args
    }};
}

fn pin<'py>(source: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if source.is_truthy()? {
        default_json(source).map(Some)
    } else {
        Ok(None)
    }
}

fn connection<'py>(conn: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if conn.is_truthy()? {
        conn.getattr("id").map(Some)
    } else {
        Ok(None)
    }
}

fn protected(conn: &Value<'_>) -> PyResult<bool> {
    Ok(!conn.is_none()
        && (conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()?))
}

#[pyfunction]
pub(super) fn scan_insert<'py>(
    identity: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
    engine: (Value<'py>, Value<'py>, Value<'py>),
    document: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
    pages: &Value<'py>,
) -> PyResult<Changes<'py>> {
    let (sid, uid, queued, now) = identity;
    let (conn, model, mcp) = engine;
    let (name, source, origin, attachment) = document;
    let (ready, rows) = scan_rows(&sid, &uid, pages)?;
    let args = params!(
        pages.py(),
        sid,
        uid,
        connection(&conn)?,
        model,
        name,
        source,
        origin,
        attachment,
        pages.len()?,
        ready,
        queued,
        now,
        pin(&mcp)?
    );
    Ok((
        (
            concat!(
                "INSERT INTO scans(id, user_id, connection_id, model, name, source_media_id, origin,",
                " attachment_id, pages, done_pages, state, detail, created, mcp_source)",
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)"
            ),
            args,
        ),
        (
            "INSERT INTO scan_pages(scan_id, user_id, n, media_id, state, text) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        ),
    ))
}

#[pyfunction]
pub(super) fn scan_layer_start<'py>(row: &Value<'py>, queued: &str) -> PyResult<Query<'py>> {
    let py = row.py();
    let prior = obj!(py, "state"=>row.get_item("state")?, "detail"=>row.get_item("detail")?, "finished"=>row.get_item("finished")?);
    let data = json_encode(&prior, false, true, false, None, None)?;
    Ok((
        "UPDATE scans SET state = 'queued', detail = ?, finished = NULL, layer_prior = ? WHERE id = ?",
        params!(py, queued, data, row.get_item("id")?),
    ))
}

#[pyfunction]
pub(super) fn scan_layer_finish<'py>(
    prior: &Value<'py>,
    sid: &Value<'py>,
) -> PyResult<Option<Query<'py>>> {
    if prior.is_none() {
        return Ok(None);
    }
    let data = prior.get_item("layer_prior")?;
    if data.is_none() {
        return Ok(None);
    }
    let was = json_decode(&data)?;
    Ok(Some((
        "UPDATE scans SET state = ?, detail = ?, finished = ?, layer_prior = NULL WHERE id = ?",
        params!(
            sid.py(),
            was.get_item("state")?,
            was.get_item("detail")?,
            was.get_item("finished")?,
            sid
        ),
    )))
}

#[pyfunction]
pub(super) fn scan_store_page<'py>(
    sid: &Value<'py>,
    n: i64,
    state: &str,
    text: &Value<'py>,
    reason: &Value<'py>,
    original: &Value<'py>,
) -> PyResult<Changes<'py>> {
    let py = sid.py();
    Ok((
        (
            concat!(
                "UPDATE scan_pages SET state = ?, text = ?, detail = ?, recognized = ?",
                " WHERE scan_id = ? AND n = ?"
            ),
            params!(py, state, text, reason, original, sid, n),
        ),
        (
            "UPDATE scans SET done_pages = done_pages + 1 WHERE id = ?",
            params!(py, sid),
        ),
    ))
}

#[pyfunction]
pub(super) fn scan_attachment_update<'py>(
    attachment: &Value<'py>,
    text: &Value<'py>,
    edited: bool,
) -> PyResult<Option<Query<'py>>> {
    if attachment.is_none() {
        return Ok(None);
    }
    let sql = if edited {
        "UPDATE attachments SET text = ?, chars = ? WHERE id = ? AND message_id IS NULL"
    } else {
        "UPDATE attachments SET text = ?, chars = ? WHERE id = ? AND (message_id IS NULL OR text IS NULL)"
    };
    Ok(Some((
        sql,
        params!(attachment.py(), text, text.len()?, attachment),
    )))
}

#[pyfunction]
pub(super) fn scan_queue_query(uid: i64, count: bool) -> (&'static str, (i64,)) {
    let sql = if count {
        "SELECT count(*) FROM scans WHERE user_id = ? AND state = 'queued'"
    } else {
        "SELECT id FROM scans WHERE user_id = ? AND state = 'queued' ORDER BY created, rowid LIMIT 1"
    };
    (sql, (uid,))
}

#[pyfunction]
pub(super) fn document_restart(translations: bool) -> (&'static str, &'static str) {
    if translations {
        (
            concat!(
                "SELECT id, user_id, kind = 'photo' AND source IS NULL AS spotting FROM translations",
                " WHERE state IN ('working', 'cancelling')"
            ),
            concat!(
                "SELECT id, user_id, kind, connection_id, model, mcp_source, source IS NOT NULL AS has_source",
                " FROM translations WHERE state='queued' AND deleted IS NULL",
                " AND user_id IN (SELECT id FROM users WHERE disabled=0) ORDER BY created,rowid"
            ),
        )
    } else {
        (
            concat!(
                "SELECT id, user_id, connection_id, state FROM scans s WHERE state IN ('working', 'cancelling')",
                " OR (state = 'queued' AND origin = 'chat'",
                " AND EXISTS (SELECT 1 FROM attachments a WHERE a.id = s.attachment_id AND a.message_id IS NOT NULL))"
            ),
            concat!(
                "SELECT s.id, s.user_id, s.connection_id, s.mcp_source, s.deleted, u.disabled",
                " FROM scans s JOIN users u ON u.id=s.user_id WHERE s.state='queued'",
                " ORDER BY s.created, s.rowid"
            ),
        )
    }
}

#[pyfunction]
pub(super) fn document_begin<'py>(job: &Value<'py>, translations: bool) -> PyResult<Query<'py>> {
    let py = job.py();
    let id = job.getattr("id")?;
    let stage = job.getattr("stage")?;
    if translations {
        let clean = protected(&job.getattr("conn")?)?;
        Ok((
            concat!(
                "UPDATE translations SET state = 'working', detail = ?,",
                " cleaner_used = CASE WHEN ? THEN 1 ELSE cleaner_used END",
                " WHERE id = ? AND state = 'queued' AND finished IS NULL RETURNING *"
            ),
            params!(py, stage, clean, id),
        ))
    } else {
        Ok((
            "UPDATE scans SET state = 'working', detail = ? WHERE id = ?",
            params!(py, stage, id),
        ))
    }
}

#[pyfunction]
pub(super) fn document_outcome<'py>(
    id: &Value<'py>,
    state: &str,
    detail: &str,
    now: &Value<'py>,
    text: &Value<'py>,
    translations: bool,
) -> PyResult<Query<'py>> {
    let sql = if translations {
        "UPDATE translations SET state = ?, detail = ?, finished = ?, text = ? WHERE id = ? AND finished IS NULL"
    } else {
        "UPDATE scans SET state = ?, detail = ?, finished = ?, text = ? WHERE id = ? AND finished IS NULL"
    };
    Ok((sql, params!(id.py(), state, detail, now, text, id)))
}

const PARTS: &str = concat!(
    "INSERT INTO translation_parts(translation_id, n, source, sep, box, state)",
    " VALUES (?, ?, ?, ?, ?, 'waiting')"
);

#[pyfunction]
pub(super) fn translation_insert<'py>(
    identity: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
    engine: (Value<'py>, Value<'py>, Value<'py>),
    document: (Value<'py>, Value<'py>, Value<'py>, Value<'py>),
    languages: (Value<'py>, Value<'py>),
    source: &Value<'py>,
    blocks: &Value<'py>,
    maximum: usize,
) -> PyResult<Changes<'py>> {
    let (tid, uid, queued, now) = identity;
    let (conn, model, mcp) = engine;
    let (kind, name, media, scan) = document;
    let py = source.py();
    let rows = translation_rows(&tid, source, blocks, maximum)?;
    let args = params!(
        py,
        tid,
        uid,
        kind,
        connection(&conn)?,
        model,
        languages.0,
        languages.1,
        name,
        media,
        scan,
        source,
        rows.len(),
        queued,
        now,
        i32::from(protected(&conn)?),
        pin(&mcp)?
    );
    Ok((
        (
            concat!(
                "INSERT INTO translations(id, user_id, kind, connection_id, model, source_lang, target_lang,",
                " name, source_media_id, scan_id, source, parts, state, detail, created, cleaner_used, mcp_source)",
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)"
            ),
            args,
        ),
        (PARTS, PyList::new(py, rows)?),
    ))
}

#[pyfunction]
pub(super) fn translation_source<'py>(
    tid: &Value<'py>,
    source: &Value<'py>,
    rows: &Bound<'py, PyList>,
) -> PyResult<Changes<'py>> {
    Ok((
        (
            "UPDATE translations SET source = ?, parts = ? WHERE id = ?",
            params!(tid.py(), source, rows.len(), tid),
        ),
        (PARTS, rows.clone()),
    ))
}

#[pyfunction]
pub(super) fn translation_resume<'py>(tid: &Value<'py>, queued: &str) -> PyResult<Changes<'py>> {
    Ok((
        (
            concat!(
                "UPDATE translation_parts SET state = 'waiting', detail = NULL",
                " WHERE translation_id = ? AND state = 'failed'"
            ),
            params!(tid.py(), tid),
        ),
        (
            "UPDATE translations SET state = 'queued', detail = ?, finished = NULL WHERE id = ?",
            params!(tid.py(), queued, tid),
        ),
    ))
}

#[pyfunction]
pub(super) fn translation_mcp_entry<'py>(
    uid: i64,
    rid: &Value<'py>,
    meta: &Value<'py>,
    text: &Value<'py>,
    row: &Value<'py>,
    completed: (&str, Value<'py>),
    maximum: usize,
) -> PyResult<Changes<'py>> {
    let py = rid.py();
    let source = meta.get_item("source")?;
    let title = translation_name(source.extract()?, maximum);
    let model = row.get_item("model")?;
    let args = params!(
        py,
        rid,
        uid,
        if model.is_truthy()? {
            model
        } else {
            row.get_item("server")?
        },
        meta.get_item("source_lang")?,
        meta.get_item("target_lang")?,
        title,
        &source,
        text,
        completed.0,
        row.get_item("created")?,
        completed.1
    );
    Ok((
        (
            concat!(
                "INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name,",
                " source, text, parts, done_parts, state, detail, created, finished)",
                " VALUES (?, ?, 'text', ?, ?, ?, ?, ?, ?, 1, 1, 'done', ?, ?, ?)"
            ),
            args,
        ),
        (
            "INSERT INTO translation_parts(translation_id, n, source, text, state) VALUES (?, 1, ?, ?, 'done')",
            params!(py, rid, source, text),
        ),
    ))
}

#[pyfunction]
pub(super) fn translation_save_part<'py>(
    tid: &Value<'py>,
    n: i64,
    text: &Value<'py>,
    failure: &Value<'py>,
) -> PyResult<Vec<Query<'py>>> {
    let py = tid.py();
    if failure.is_none() {
        Ok(vec![
            (
                "UPDATE translation_parts SET state = 'done', text = ?, detail = NULL WHERE translation_id = ? AND n = ?",
                params!(py, text, tid, n),
            ),
            (
                "UPDATE translations SET done_parts = done_parts + 1 WHERE id = ?",
                params!(py, tid),
            ),
        ])
    } else {
        Ok(vec![(
            "UPDATE translation_parts SET state = 'failed', detail = ? WHERE translation_id = ? AND n = ?",
            params!(py, failure, tid, n),
        )])
    }
}

#[pyfunction]
pub(super) fn translation_previous<'py>(job: &Value<'py>, n: i64) -> PyResult<Option<Query<'py>>> {
    if n < 2 {
        return Ok(None);
    }
    let conn = job.getattr("conn")?;
    if !conn.is_none() && conn.getattr("cleaner")?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some((
        "SELECT source, text FROM translation_parts WHERE translation_id = ? AND n = ? AND state = 'done'",
        params!(job.py(), job.getattr("id")?, n - 1),
    )))
}

#[pyfunction]
pub(super) fn translation_trash<'py>(
    row: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Vec<Query<'py>>> {
    let py = row.py();
    let mut changes = vec![(
        "UPDATE translations SET deleted = ? WHERE id = ?",
        params!(py, now, row.get_item("id")?),
    )];
    let scan = row.get_item("scan_id")?;
    if !scan.is_none()
        && !row.get_item("source_media_id")?.is_none()
        && !row.get_item("scan_shared")?.is_truthy()?
    {
        changes.push((
            concat!(
                "UPDATE scans SET deleted = ?, trashed_with_translation = 1",
                " WHERE id = ? AND user_id = ? AND deleted IS NULL"
            ),
            params!(py, now, scan, row.get_item("user_id")?),
        ));
    }
    Ok(changes)
}

#[pyfunction]
pub(super) fn translation_remove_scan<'py>(
    uid: i64,
    tid: &Value<'py>,
    scan: &Value<'py>,
) -> PyResult<Option<Query<'py>>> {
    if scan.is_none() {
        return Ok(None);
    }
    Ok(Some((
        concat!(
            "SELECT id, source_media_id, state, deleted FROM scans",
            " WHERE id = ? AND user_id = ? AND deleted IS NOT NULL AND trashed_with_translation = 1",
            " AND NOT EXISTS (SELECT 1 FROM translations WHERE user_id = ? AND scan_id = ? AND id != ?)"
        ),
        params!(tid.py(), scan, uid, uid, scan, tid),
    )))
}

#[pyfunction]
pub(super) fn translation_remove<'py>(uid: i64, tid: &Value<'py>) -> PyResult<Changes<'py>> {
    Ok((
        (
            "DELETE FROM translations WHERE id = ?",
            params!(tid.py(), tid),
        ),
        (
            concat!(
                "DELETE FROM mcp_section_jobs WHERE user_id = ? AND section = 'translate' AND id = ?",
                " AND json_extract(result, '$.translation_id') = id"
            ),
            params!(tid.py(), uid, tid),
        ),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_insert, m)?)?;
    m.add_function(wrap_pyfunction!(scan_layer_start, m)?)?;
    m.add_function(wrap_pyfunction!(scan_layer_finish, m)?)?;
    m.add_function(wrap_pyfunction!(scan_store_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_attachment_update, m)?)?;
    m.add_function(wrap_pyfunction!(scan_queue_query, m)?)?;
    m.add_function(wrap_pyfunction!(document_restart, m)?)?;
    m.add_function(wrap_pyfunction!(document_begin, m)?)?;
    m.add_function(wrap_pyfunction!(document_outcome, m)?)?;
    m.add_function(wrap_pyfunction!(translation_insert, m)?)?;
    m.add_function(wrap_pyfunction!(translation_source, m)?)?;
    m.add_function(wrap_pyfunction!(translation_resume, m)?)?;
    m.add_function(wrap_pyfunction!(translation_mcp_entry, m)?)?;
    m.add_function(wrap_pyfunction!(translation_save_part, m)?)?;
    m.add_function(wrap_pyfunction!(translation_previous, m)?)?;
    m.add_function(wrap_pyfunction!(translation_trash, m)?)?;
    m.add_function(wrap_pyfunction!(translation_remove_scan, m)?)?;
    m.add_function(wrap_pyfunction!(translation_remove, m)?)?;
    Ok(())
}
