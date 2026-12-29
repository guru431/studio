//! Запросы чтения истории. Все значения запроса передаются SQLite отдельно от SQL.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn lock_expired(row: &Value<'_>, now: f64, grace: f64) -> PyResult<bool> {
    if !row.is_truthy()? || !row.get_item("screen_lock")?.is_truthy()? {
        return Ok(false);
    }
    let seen = row.get_item("seen")?;
    Ok(seen.is_none()
        || now - seen.extract::<f64>()?
            > row.get_item("screen_lock_timeout")?.extract::<f64>()? + grace)
}

#[pyfunction]
pub(super) fn lock_selection(values: Vec<String>, sections: Vec<String>) -> HashSet<String> {
    if values.iter().any(|v| v == "*") {
        sections
    } else {
        values
    }
    .into_iter()
    .collect()
}

pub(super) fn hidden_query(
    chat: bool,
    ocr: bool,
    translate: bool,
    translations: bool,
) -> (String, usize) {
    let mut parts = Vec::new();
    if translations {
        if ocr {
            parts.push("SELECT id FROM translations WHERE user_id = ? AND scan_id IS NOT NULL AND source_media_id IS NULL");
        } else if chat {
            parts.push("SELECT t.id FROM translations t JOIN scans s ON s.id=t.scan_id AND s.user_id=t.user_id WHERE t.user_id=? AND s.origin='chat'");
        }
    } else {
        if chat {
            parts.push("SELECT id FROM scans WHERE user_id = ? AND origin = 'chat'");
        }
        if translate {
            parts
                .push("SELECT scan_id FROM translations WHERE user_id = ? AND scan_id IS NOT NULL");
        }
    }
    (parts.join(" UNION "), parts.len())
}

#[pyfunction]
pub(super) fn hidden_records<'py>(
    uid: i64,
    closed: &Value<'py>,
    translations: bool,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    let (sql, n) = hidden_query(
        closed.contains("chat")?,
        closed.contains("ocr")?,
        closed.contains("translate")?,
        translations,
    );
    Ok((sql, PyTuple::new(closed.py(), std::iter::repeat_n(uid, n))?))
}

pub(super) fn marks(count: usize, sep: &str) -> String {
    vec!["?"; count].join(sep)
}

type Interval = (Option<f64>, Option<f64>);
type Queries<'py> = (Option<String>, String, List<'py>);

#[pyfunction]
pub(super) fn search_queries<'py>(
    uid: i64,
    body: &Value<'py>,
    query: &str,
    project_access: bool,
    hidden: Vec<String>,
    interval: Interval,
    clauses: (String, String, String),
) -> PyResult<Queries<'py>> {
    let (known, trashed, unchosen) = clauses;
    let args = PyList::new(
        body.py(),
        std::iter::repeat_n(uid, 1 + trashed.matches('?').count()),
    )?;
    let mut conditions = vec!["d.user_id = ?".to_owned(), known, trashed, unchosen];
    let project = body.getattr("project_id")?;
    if !project.is_none() {
        conditions.extend(["d.section = 'chat'", "d.part <> 'title'",
        "d.item IN (SELECT id FROM chats WHERE project_id = ? AND user_id = ? AND deleted IS NULL AND (protected_used = 0 OR ?))"].map(String::from));
        args.append(project)?;
        args.append(uid)?;
        args.append(project_access)?;
    }
    if !hidden.is_empty() {
        conditions.push(format!("d.section NOT IN ({})", marks(hidden.len(), ",")));
        for section in &hidden {
            args.append(section)?;
        }
        let closed = |name: &str| hidden.iter().any(|s| s == name);
        for section in ["ocr", "translate"] {
            let (sub, n) = hidden_query(
                closed("chat"),
                closed("ocr"),
                closed("translate"),
                section == "translate",
            );
            if n > 0 {
                conditions.push(format!(
                    "NOT (d.section = '{section}' AND d.item IN ({sub}))"
                ));
                for _ in 0..n {
                    args.append(uid)?;
                }
            }
        }
    }
    for column in ["section", "model"] {
        let value = body.getattr(column)?;
        if value.is_truthy()? {
            conditions.push(format!("d.{column} = ?"));
            args.append(value)?;
        }
    }
    for (condition, stamp) in [
        ("d.created >= ?", interval.0),
        ("d.created < ?", interval.1),
    ] {
        if let Some(value) = stamp {
            conditions.push(condition.to_owned());
            args.append(value)?;
        }
    }
    // CROSS JOIN оставляет FTS5 внешним циклом при курсоре и фильтрах.
    let source = if query.is_empty() {
        "search_docs d"
    } else {
        conditions.insert(0, "search MATCH ?".to_owned());
        args.insert(0, query)?;
        "search CROSS JOIN search_docs d ON d.id = search.rowid"
    };
    let cond = conditions.join(" AND ");
    let before = body.getattr("before")?;
    let (previous, cursor) = if before.is_none() {
        (None, "")
    } else {
        for field in ["created", "item", "part"] {
            args.append(before.getattr(field)?)?;
        }
        (
            Some(format!(
                "SELECT DISTINCT d.item FROM {source} WHERE {cond} AND d.section = 'chat' AND (d.created, d.item, d.part) >= (?, ?, ?)"
            )),
            " AND (d.created, d.item, d.part) < (?, ?, ?)",
        )
    };
    let sql = format!(
        "SELECT d.id AS doc, d.section, d.item, d.part, d.model, d.created FROM {source} WHERE {cond}{cursor} ORDER BY d.created DESC, d.item DESC, d.id DESC"
    );
    Ok((previous, sql, args))
}

#[pyfunction]
pub(super) fn search_detail_query(
    section: &str,
    count: usize,
    titles: &Bound<'_, PyDict>,
    thumbnails: &Bound<'_, PyDict>,
) -> PyResult<String> {
    let (table, column): (String, String) = titles.as_any().get_item(section)?.extract()?;
    let (fields, joins) = if section == "chat" {
        (", COALESCE(am.id, m.id) AS message, CASE WHEN am.id IS NOT NULL THEN a.name END AS attachment",
        concat!(" LEFT JOIN messages m ON m.id = d.part AND m.chat_id = t.id AND d.part <> 'title'",
        " LEFT JOIN attachments a ON a.id = d.part AND a.user_id = d.user_id AND d.part <> 'title'",
        " LEFT JOIN messages am ON am.id = a.message_id AND am.chat_id = t.id").to_owned())
    } else if let Some(field) = thumbnails.get_item(section)? {
        (
            ", md.id AS thumbnail",
            format!(
                " LEFT JOIN media md ON md.id = t.{} AND md.user_id = t.user_id AND md.has_thumb = 1 AND md.mime LIKE 'image/%'",
                field.extract::<&str>()?
            ),
        )
    } else {
        ("", String::new())
    };
    // Поиск по первичному ключу страницы вместо обхода всего индекса учётки.
    Ok(format!(
        "SELECT d.id AS doc, t.{column} AS title{fields} FROM search_docs d NOT INDEXED LEFT JOIN {table} t ON t.id = d.item AND t.user_id = d.user_id AND t.deleted IS NULL{joins} WHERE d.user_id = ? AND d.id IN ({})",
        marks(count, ",")
    ))
}

#[pyfunction]
pub(super) fn job_queries(
    table: &str,
    columns: &str,
    current: usize,
    finished: usize,
    sub: &str,
) -> (String, String) {
    let mut skip = String::from(" AND deleted IS NULL");
    if !sub.is_empty() {
        skip.push_str(&format!(" AND id NOT IN ({sub})"));
    }
    let prefix = format!("SELECT {columns} FROM {table} WHERE user_id = ? AND state IN ");
    (
        format!(
            "{prefix}({}){skip} ORDER BY created DESC",
            marks(current, ", ")
        ),
        format!(
            "{prefix}({}) AND finished >= ?{skip} ORDER BY finished DESC LIMIT ?",
            marks(finished, ", ")
        ),
    )
}

/// Составной курсор по времени и id. Для перехода вперёд сначала отбираем ближайшие новые
/// строки, затем возвращаем обычный порядок ленты. Все фильтры передаются параметрами.
#[pyfunction]
pub(super) fn history_cursor<'py>(
    projection: (&str, &str, &str),
    uid: i64,
    extra_args: &Value<'py>,
    before: &Value<'py>,
    before_id: &Value<'py>,
    after: &Value<'py>,
    limit: &Value<'py>,
) -> PyResult<(String, List<'py>)> {
    let (table, columns, extra) = projection;
    let args = PyList::new(extra_args.py(), [uid])?;
    for value in extra_args.try_iter()? {
        args.append(value?)?;
    }
    let mut sql = format!("SELECT {columns} FROM {table} WHERE user_id = ?{extra}");
    if !after.is_none() {
        let stamp = after.get_item(0)?;
        args.append(&stamp)?;
        args.append(&stamp)?;
        args.append(after.get_item(1)?)?;
        sql = format!(
            "SELECT * FROM ({sql} AND (created > ? OR (created = ? AND id > ?)) ORDER BY created, id LIMIT ?) ORDER BY created DESC, id DESC"
        );
    } else {
        if !before.is_none() {
            args.append(before)?;
            if before_id.is_none() {
                sql.push_str(" AND created < ?");
            } else {
                sql.push_str(" AND (created < ? OR (created = ? AND id < ?))");
                args.append(before)?;
                args.append(before_id)?;
            }
        }
        sql.push_str(" ORDER BY created DESC, id DESC LIMIT ?");
    }
    args.append(limit)?;
    Ok((sql, args))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(history_cursor, m)?)?;
    m.add_function(wrap_pyfunction!(lock_expired, m)?)?;
    m.add_function(wrap_pyfunction!(lock_selection, m)?)?;
    m.add_function(wrap_pyfunction!(hidden_records, m)?)?;
    m.add_function(wrap_pyfunction!(search_queries, m)?)?;
    m.add_function(wrap_pyfunction!(search_detail_query, m)?)?;
    m.add_function(wrap_pyfunction!(job_queries, m)?)?;
    Ok(())
}
