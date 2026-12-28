//! Запросы документов. Данные и значения фильтров передаются отдельными параметрами.
use crate::history_queries::marks;
use crate::scan_jobs::scan_retry;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

fn add_list(args: &List<'_>, values: &Value<'_>) -> PyResult<String> {
    let before = args.len();
    args.call_method1("extend", (values,))?;
    Ok(marks(args.len() - before, ", "))
}

#[pyfunction]
pub(super) fn scan_pending_query<'py>(
    uid: i64,
    running: &Value<'py>,
    attachments: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(running.py(), [uid])?;
    let states = add_list(&args, running)?;
    let ids = add_list(&args, attachments)?;
    Ok((
        format!(
            "SELECT id FROM scans WHERE user_id = ? AND state IN ({states}) AND attachment_id IN ({ids}) ORDER BY created, rowid"
        ),
        args,
    ))
}

#[pyfunction]
pub(super) fn scan_progress_query<'py>(ids: &Value<'py>) -> PyResult<Query<'py>> {
    let args = PyList::empty(ids.py());
    let seq = add_list(&args, ids)?;
    Ok((
        format!(
            "SELECT count(*), coalesce(sum(state != 'waiting'), 0) FROM scan_pages WHERE scan_id IN ({seq}) AND state != 'layer'"
        ),
        args,
    ))
}

#[pyfunction]
pub(super) fn scan_occupancy_query<'py>(
    uid: Option<i64>,
    running: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::empty(running.py());
    let owner = if let Some(id) = uid {
        args.append(id)?;
        "user_id = ? AND "
    } else {
        ""
    };
    let states = add_list(&args, running)?;
    Ok((
        format!("SELECT 1 FROM scans WHERE {owner}state IN ({states}) LIMIT 1"),
        args,
    ))
}

#[pyfunction]
pub(super) fn scan_retry_query<'py>(sid: &Value<'py>, page: &Value<'py>) -> PyResult<Query<'py>> {
    let args = PyList::new(sid.py(), [sid])?;
    let filter = if page.is_none() {
        "state IN ('failed', 'waiting')"
    } else {
        args.append(page)?;
        "n = ? AND state = 'failed'"
    };
    Ok((
        format!("SELECT n, state FROM scan_pages WHERE scan_id = ? AND {filter}"),
        args,
    ))
}

#[pyfunction]
pub(super) fn scan_retry_updates<'py>(
    sid: &Value<'py>,
    pages: &Value<'py>,
    row: &Value<'py>,
    queued: &str,
) -> PyResult<Vec<Query<'py>>> {
    let py = sid.py();
    let (numbers, counted) = scan_retry(pages)?;
    let seq = marks(numbers.len(), ", ");
    let args = PyList::new(py, numbers)?;
    args.insert(0, sid)?;
    let job = PyList::new(py, [queued])?;
    job.append(counted)?;
    job.append(sid)?;
    let mut changes=vec![
        (format!("UPDATE scan_pages SET state = 'waiting', text = NULL, detail = NULL WHERE scan_id = ? AND n IN ({seq})"),args),
        ("UPDATE scans SET state = 'queued', detail = ?, finished = NULL, done_pages = done_pages - ?, layer_prior = NULL WHERE id = ?".to_owned(),job)
    ];
    let attachment = row.get_item("attachment_id")?;
    if !attachment.is_none() {
        let args = PyList::new(py, [attachment, row.get_item("state")?])?;
        changes.push(("UPDATE attachments SET text = NULL, chars = 0 WHERE id = ? AND (message_id IS NULL OR ? != 'done')".to_owned(),args));
    }
    Ok(changes)
}

#[pyfunction]
pub(super) fn translation_queue_query<'py>(
    uid: i64,
    kinds: &Value<'py>,
    count: bool,
) -> PyResult<Query<'py>> {
    let args = PyList::new(kinds.py(), [uid])?;
    let seq = add_list(&args, kinds)?;
    let (what, order) = if count {
        ("count(*)", "")
    } else {
        ("id", " ORDER BY created, rowid LIMIT 1")
    };
    Ok((
        format!(
            "SELECT {what} FROM translations WHERE user_id = ? AND state = 'queued' AND kind IN ({seq}){order}"
        ),
        args,
    ))
}

#[pyfunction]
fn translation_columns(blocked: &str, chars: usize) -> String {
    let head = |field: &str| {
        format!(
            "(SELECT substr({field}, 1, {chars}) FROM translation_parts WHERE translation_id = translations.id AND n = 1)"
        )
    };
    format!(
        concat!(
            "id, user_id, kind, connection_id, model, source_lang, target_lang, detected_lang, result_lang, name,",
            " source_media_id, scan_id, parts, done_parts, state, detail, created, finished, cleaner_used, mcp_source,",
            " {} AS mcp_share_blocked, source IS NOT NULL AS has_source, {} AS source_head, {} AS text_head,",
            " kind = 'file' AND EXISTS (SELECT 1 FROM translation_parts WHERE translation_id = translations.id",
            " AND n = 1 AND instr(box, '\"layout\"') > 0) AS has_layout,",
            " scan_id IS NOT NULL AND EXISTS (SELECT 1 FROM translations AS o WHERE o.user_id = translations.user_id",
            " AND o.scan_id = translations.scan_id AND o.id != translations.id AND o.deleted IS NULL) AS scan_shared"
        ),
        blocked,
        head("source"),
        head("text")
    )
}

#[pyfunction]
pub(super) fn translation_parts_query<'py>(
    tid: &Value<'py>,
    kind: &str,
    start: &Value<'py>,
) -> PyResult<Query<'py>> {
    let args = PyList::new(tid.py(), [start.eq(0)? || kind == "photo"])?;
    args.append(tid)?;
    args.append(start)?;
    Ok((concat!("SELECT n, CASE WHEN ? OR state != 'waiting' THEN source END AS source, sep, box, text, state, detail",
        " FROM translation_parts WHERE translation_id = ? AND n > ? ORDER BY n").to_owned(),args))
}

#[pyfunction]
pub(crate) fn knowledge_index_queries(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let eligible = concat!(
        "kb_documents.deleted IS NULL AND (kb_id IS NULL OR EXISTS (SELECT 1 FROM knowledge_bases b",
        " WHERE b.id=kb_documents.kb_id AND b.deleted IS NULL)) AND (kb_documents.user_id IS NULL OR EXISTS",
        " (SELECT 1 FROM users u WHERE u.id=kb_documents.user_id AND u.disabled=0))"
    );
    let rebuild = format!("UPDATE kb_documents SET state = 'queued' WHERE {eligible}");
    let missing = format!(
        "{rebuild} AND state = 'ready' AND attachment_id IS NULL AND EXISTS (SELECT 1 FROM kb_chunks WHERE doc_id = kb_documents.id AND vector IS NULL)"
    );
    Ok(obj!(py,"rebuild"=>rebuild,
        "next"=>format!("SELECT id,user_id FROM kb_documents WHERE state = 'queued' AND {eligible} ORDER BY created LIMIT 1"),
        "active"=>format!("SELECT 1 FROM kb_documents WHERE id=? AND {eligible}"),"missing"=>missing))
}

#[pyfunction]
pub(crate) fn knowledge_document_query<'py>(
    ident: &Value<'py>,
    by_base: bool,
) -> PyResult<Query<'py>> {
    let key = if by_base { "kb_id" } else { "id" };
    Ok((
        format!(
            "SELECT * FROM kb_documents WHERE {key} = ? AND deleted IS NULL ORDER BY created, rowid"
        ),
        PyList::new(ident.py(), [ident])?,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_pending_query, m)?)?;
    m.add_function(wrap_pyfunction!(scan_progress_query, m)?)?;
    m.add_function(wrap_pyfunction!(scan_occupancy_query, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retry_query, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retry_updates, m)?)?;
    m.add_function(wrap_pyfunction!(translation_queue_query, m)?)?;
    m.add_function(wrap_pyfunction!(translation_columns, m)?)?;
    m.add_function(wrap_pyfunction!(translation_parts_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_index_queries, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_document_query, m)?)?;
    Ok(())
}
