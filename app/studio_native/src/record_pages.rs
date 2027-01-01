//! Курсоры и параметризованные запросы. Имена таблиц и столбцов задаёт код сервера.
use crate::history_queries::marks;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Query<'py> = (String, Bound<'py, PyTuple>);

fn query<'py>(sql: String, py: Python<'py>, args: Vec<Value<'py>>) -> PyResult<Query<'py>> {
    Ok((sql, PyTuple::new(py, args)?))
}

fn fields<'py>(rows: &Value<'py>, key: &str, args: &mut Vec<Value<'py>>) -> PyResult<()> {
    for row in rows.try_iter()? {
        args.push(row?.get_item(key)?);
    }
    Ok(())
}

#[pyfunction]
pub(super) fn archive_page<'py>(
    table: &str,
    owner: &Value<'py>,
    live: &str,
    last: &Value<'py>,
    limit: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut args = vec![owner.clone()];
    let filter = if last.is_none() {
        ""
    } else {
        let created = last.get_item("created")?;
        args.extend([created.clone(), created, last.get_item("id")?]);
        " AND (created > ? OR (created = ? AND id > ?))"
    };
    args.push(limit.clone());
    query(
        format!(
            "SELECT * FROM {table} WHERE user_id = ?{live}{filter} ORDER BY created, id LIMIT ?"
        ),
        owner.py(),
        args,
    )
}

#[pyfunction]
pub(super) fn archive_gallery_page<'py>(
    query: &str,
    owner: &Value<'py>,
    last: &Value<'py>,
    limit: &Value<'py>,
) -> PyResult<Query<'py>> {
    let py = owner.py();
    let (created, id) = if last.is_none() {
        (
            (-1i32).into_pyobject(py)?.into_any(),
            "".into_pyobject(py)?.into_any(),
        )
    } else {
        (last.get_item("created")?, last.get_item("id")?)
    };
    Ok((
        format!(
            "SELECT * FROM ({query}) WHERE user_id = ? AND (created, id) > (?, ?) ORDER BY created, id LIMIT ?"
        ),
        PyTuple::new(py, [owner.clone(), created, id, limit.clone()])?,
    ))
}

#[pyfunction]
pub(super) fn archive_parts<'py>(
    kind: &str,
    owner: &Value<'py>,
    rows: &Value<'py>,
    live: &str,
) -> PyResult<Query<'py>> {
    let marks = marks(rows.len()?, ", ");
    let mut args = vec![];
    // У частей перевода нет user_id. В запрос попадут только уже отобранные переводы.
    if kind != "translations" {
        args.push(owner.clone());
    }
    fields(rows, "id", &mut args)?;
    let sql = match kind {
        "transcripts" => format!(
            "SELECT f.transcript_id, f.media_id, m.download_name FROM transcript_files f \
            JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id \
            WHERE f.user_id = ? AND f.transcript_id IN ({marks}) ORDER BY f.rowid"
        ),
        "scans" => format!(
            "SELECT scan_id, n, state, text, recognized, detail, media_id FROM scan_pages \
            WHERE user_id = ? AND scan_id IN ({marks}) ORDER BY scan_id, n"
        ),
        "voices" => format!(
            "SELECT * FROM voice_samples s WHERE user_id = ? AND voice_id IN ({marks}) \
            AND {live} ORDER BY created, id"
        ),
        "translations" => format!(
            "SELECT p.translation_id, t.kind = 'photo' AS photo, p.n, p.state, p.detail, \
            CASE WHEN t.kind = 'photo' THEN p.source END AS source, \
            CASE WHEN t.kind = 'photo' THEN p.text END AS text, p.box \
            FROM translation_parts p JOIN translations t ON t.id = p.translation_id \
            WHERE p.translation_id IN ({marks}) ORDER BY p.translation_id, p.n"
        ),
        _ => return Err(PyValueError::new_err("archive")),
    };
    query(sql, owner.py(), args)
}

#[pyfunction]
pub(super) fn archive_protected<'py>(
    table: &str,
    owner: &Value<'py>,
    rows: &Value<'py>,
    policy: &str,
) -> PyResult<Query<'py>> {
    let mut args = vec![owner.clone()];
    fields(rows, "id", &mut args)?;
    let m = marks(args.len() - 1, ",");
    query(
        format!("SELECT 1 FROM {table} WHERE user_id = ? AND id IN ({m}) AND {policy}"),
        owner.py(),
        args,
    )
}

#[pyfunction]
pub(super) fn archive_sources<'py>(source_ids: &Value<'py>) -> PyResult<Query<'py>> {
    let ids = source_ids.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    let m = marks(ids.len(), ",");
    query(
        format!("SELECT count(*) FROM mcp_servers WHERE protected = 0 AND id IN ({m})"),
        source_ids.py(),
        ids,
    )
}

#[pyfunction]
pub(super) fn search_snippets<'py>(
    page: &Value<'py>,
    mark: &Value<'py>,
    tokens: &Value<'py>,
    r#match: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut args = mark.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    args.extend([tokens.clone(), r#match.clone()]);
    fields(page, "doc", &mut args)?;
    let m = marks(page.len()?, ",");
    query(
        format!(
            "SELECT rowid, snippet(search, 0, ?, ?, '…', ?) FROM search WHERE search MATCH ? AND rowid IN ({m})"
        ),
        page.py(),
        args,
    )
}

#[pyfunction]
pub(super) fn search_models<'py>(
    owner: &Value<'py>,
    trashed: &str,
    unchosen: &str,
) -> PyResult<Query<'py>> {
    let args = PyTuple::new(
        owner.py(),
        std::iter::repeat_n(owner, 1 + trashed.matches('?').count()),
    )?;
    Ok((
        format!(
            "SELECT DISTINCT d.section, d.model FROM search_docs d WHERE d.user_id = ? \
        AND d.model IS NOT NULL AND {trashed} AND {unchosen} ORDER BY d.section, d.model"
        ),
        args,
    ))
}

#[pyfunction]
pub(super) fn activity_replies<'py>(
    owner: &Value<'py>,
    answers: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut args = vec![owner.clone()];
    for id in answers.try_iter()? {
        args.push(id?)
    }
    let m = marks(args.len() - 1, ", ");
    query(
        format!(
            "SELECT m.id, m.created, c.title FROM messages m JOIN chats c ON c.id = m.chat_id \
        WHERE c.user_id = ? AND c.deleted IS NULL AND m.id IN ({m})"
        ),
        owner.py(),
        args,
    )
}

#[pyfunction]
pub(super) fn activity_gallery(query: &str) -> String {
    format!(
        "SELECT * FROM ({query}) WHERE user_id = ? AND (finished >= ? OR (finished IS NULL \
        AND status IN ('queued', 'running', 'waiting_gpu', 'saving'))) GROUP BY mcp_job_id ORDER BY created DESC"
    )
}

#[pyfunction]
pub(super) fn activity_typical<'py>(
    table: &str,
    column: Option<&str>,
    model: &Value<'py>,
    recent: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut args = vec![];
    let mut filter = String::new();
    if let Some(column) = column.filter(|s| !s.is_empty()) {
        if model.is_truthy()? {
            filter = format!(" AND {column} = ?");
            args.push(model.clone());
        }
    }
    args.push(recent.clone());
    query(
        format!(
            "SELECT finished - MAX(created, COALESCE(LAG(finished) OVER (PARTITION BY user_id ORDER BY finished), created)) \
        FROM (SELECT user_id, created, finished FROM {table} WHERE state = 'done' AND finished IS NOT NULL{filter} \
        ORDER BY finished DESC LIMIT ?)"
        ),
        model.py(),
        args,
    )
}

#[pyfunction]
pub(super) fn activity_minutes(usual: Option<f64>, now: f64, since: f64) -> Option<u64> {
    let left = usual? - (now - since);
    (left > 0.).then(|| (left / 60.).ceil() as u64)
}

#[pyfunction]
pub(super) fn section_update<'py>(
    table: &str,
    changes: &Bound<'py, PyDict>,
    item: &Value<'py>,
    owner: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut cols = Vec::new();
    let mut args = Vec::new();
    for (key, value) in changes {
        cols.push(format!("{} = ?", key.extract::<&str>()?));
        args.push(value);
    }
    args.push(item.clone());
    let restriction = match table {
        "users" => "",
        "connections" => {
            args.push(owner.clone());
            " AND user_id IS ?"
        }
        _ => return Err(PyValueError::new_err("update")),
    };
    query(
        format!(
            "UPDATE {table} SET {} WHERE id = ?{restriction}",
            cols.join(", ")
        ),
        changes.py(),
        args,
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(archive_page, m)?)?;
    m.add_function(wrap_pyfunction!(archive_gallery_page, m)?)?;
    m.add_function(wrap_pyfunction!(archive_parts, m)?)?;
    m.add_function(wrap_pyfunction!(archive_protected, m)?)?;
    m.add_function(wrap_pyfunction!(archive_sources, m)?)?;
    m.add_function(wrap_pyfunction!(search_snippets, m)?)?;
    m.add_function(wrap_pyfunction!(search_models, m)?)?;
    m.add_function(wrap_pyfunction!(activity_replies, m)?)?;
    m.add_function(wrap_pyfunction!(activity_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(activity_typical, m)?)?;
    m.add_function(wrap_pyfunction!(activity_minutes, m)?)?;
    m.add_function(wrap_pyfunction!(section_update, m)?)?;
    Ok(())
}
