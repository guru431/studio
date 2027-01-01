//! Списки заданий, корзина и выгрузка. Таблицы и выражения задаёт код сервера, значения передаются отдельно.
use crate::history_queries::{hidden_query, marks};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn active_accounts<'py>(
    running: &Dict<'py>,
    gallery: &Value<'py>,
    alive: &Value<'py>,
) -> PyResult<(String, List<'py>)> {
    let mut queries = Vec::new();
    let values = PyList::empty(running.py());
    for (table, statuses) in running {
        queries.push(format!(
            "SELECT 1 FROM {table} WHERE user_id = u.id AND deleted IS NULL AND state IN ({})",
            marks(statuses.len()?, ", ")
        ));
        for state in statuses.try_iter()? {
            values.append(state?)?;
        }
    }
    queries.push("SELECT 1 FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = u.id AND c.deleted IS NULL AND m.status = 'streaming' AND (m.via = 'server' OR m.alive_at > ?)".to_owned());
    values.append(alive)?;
    let mut states = gallery
        .try_iter()?
        .map(|s| s?.extract::<String>())
        .collect::<PyResult<Vec<_>>>()?;
    states.sort_unstable();
    queries.push(format!(
        "SELECT 1 FROM mcp_section_jobs WHERE user_id = u.id AND status IN ({})",
        marks(states.len(), ", ")
    ));
    for state in states {
        values.append(state)?;
    }
    Ok((
        format!(
            "SELECT u.id FROM users u WHERE EXISTS ({})",
            queries.join(" UNION ALL ")
        ),
        values,
    ))
}

#[pyfunction]
pub(super) fn history_queries<'py>(
    uid: i64,
    hidden: &Value<'py>,
    ident: &Value<'py>,
    tables: &Dict<'py>,
) -> PyResult<List<'py>> {
    let py = hidden.py();
    let queries = PyList::empty(py);
    let chat = hidden.contains("chat")?;
    let ocr = hidden.contains("ocr")?;
    let translate = hidden.contains("translate")?;
    for (section, table) in tables {
        if hidden.contains(&section)? {
            continue;
        }
        let table = table.extract::<&str>()?;
        let mut filter = String::from("user_id=? AND deleted IS NULL");
        let args = PyList::new(py, [uid])?;
        if ident.is_truthy()? {
            filter.push_str(" AND id=?");
            args.append(ident)?;
        }
        if matches!(table, "scans" | "translations") {
            let (omit, n) = hidden_query(chat, ocr, translate, table == "translations");
            if n > 0 {
                filter.push_str(&format!(" AND id NOT IN ({omit})"));
                for _ in 0..n {
                    args.append(uid)?;
                }
            }
        }
        let counts = format!(
            "SELECT count(*), coalesce(sum(state='queued'),0) FROM {table} WHERE {filter} AND finished IS NULL"
        );
        let items = format!(
            "SELECT id, created, finished, state FROM {table} WHERE {filter} ORDER BY finished IS NULL DESC, created DESC, id LIMIT ?"
        );
        queries.append((section, counts, items, args))?;
    }
    Ok(queries)
}

#[pyfunction]
pub(super) fn visible_jobs<'py>(items: &List<'py>, hidden: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(items.py());
    for item in items {
        if !hidden.contains(item.get_item("section")?)? {
            out.append(item)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn job_results(item: &Dict<'_>, text: &Value<'_>, files: &List<'_>) -> PyResult<()> {
    if text.is_truthy()? {
        item.set_item("result_text", text)?;
    }
    if !files.is_empty() {
        let py = item.py();
        let results = item.call_method1("setdefault", ("results", PyList::empty(py)))?;
        for entry in files {
            let mut name = entry.get_item(1)?;
            if !name.is_truthy()? {
                name = item.as_any().get_item("section")?;
            }
            results.call_method1("append", (obj!(py,"name"=>name,"id"=>entry.get_item(0)?),))?;
        }
    }
    Ok(())
}

fn media_bytes(kind: &Value<'_>) -> PyResult<String> {
    let files = kind
        .getattr("files")?
        .extract::<&str>()?
        .replace(":id", "t.id");
    Ok(format!(
        "(SELECT COALESCE(SUM(size), 0) FROM media WHERE user_id = t.user_id AND id IN ({files}))"
    ))
}

#[pyfunction]
pub(super) fn trash_query(kind: &Value<'_>, alone: &str, locked: &str) -> PyResult<String> {
    let mut fields = vec!["id".to_string(), "deleted".to_string()];
    for key in ["group", "column"] {
        let col = kind.getattr(key)?.extract::<String>()?;
        if !col.is_empty() && !fields.contains(&col) {
            fields.push(col);
        }
    }
    let table = kind.getattr("table")?;
    let live = kind.getattr("live")?;
    Ok(format!(
        "SELECT {}, {} AS bytes FROM {table} t WHERE user_id = ? AND deleted IS NOT NULL{live}{alone}{locked} ORDER BY created, id",
        fields.join(", "),
        media_bytes(kind)?
    ))
}

#[pyfunction]
pub(super) fn storage_queries(
    kind: &Value<'_>,
    alone: &str,
    locked: &str,
) -> PyResult<(String, String)> {
    let table = kind.getattr("table")?;
    let live = kind.getattr("live")?;
    let column = kind.getattr("column")?;
    let group = kind.getattr("group")?;
    let group = if group.is_truthy()? {
        format!("t.{group}, t.deleted")
    } else {
        "t.id".to_owned()
    };
    let sized = media_bytes(kind)?;
    let top = format!(
        "SELECT * FROM (SELECT t.id, t.{column}, {sized} AS bytes FROM {table} t WHERE t.user_id = ? AND t.deleted IS NULL{locked}) WHERE bytes > 0 ORDER BY bytes DESC LIMIT ?"
    );
    let total = format!(
        "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM (SELECT SUM({sized}) AS bytes FROM {table} t WHERE t.user_id = ? AND t.deleted IS NOT NULL{live}{alone} GROUP BY {group})"
    );
    Ok((top, total))
}

fn expand(parts: &mut Vec<String>, entry: &Value<'_>) -> PyResult<()> {
    let (table, cols, extra): (String, Vec<String>, String) = entry.extract()?;
    for col in cols {
        parts.push(format!(
            "SELECT {col} FROM {table} WHERE user_id = ?{extra}"
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn takeout_media_query(
    sections: Vec<String>,
    refs: &Dict<'_>,
    extra_refs: &Dict<'_>,
    protected: &str,
) -> PyResult<Option<(String, usize)>> {
    let mut parts = Vec::new();
    for section in sections {
        if let Some(first) = refs.get_item(&section)? {
            expand(&mut parts, &first)?;
            if let Some(extra) = extra_refs.get_item(section)? {
                for item in extra.try_iter()? {
                    expand(&mut parts, &item?)?;
                }
            }
        }
    }
    if parts.is_empty() {
        return Ok(None);
    }
    Ok(Some((
        format!(
            "SELECT id, rel_path, mime, size, download_name, created FROM media WHERE user_id = ? AND id IN ({}) AND NOT EXISTS (SELECT 1 FROM ({protected}) a WHERE a.media_id = media.id AND a.user_id = media.user_id) ORDER BY created, id",
            parts.join(" UNION ")
        ),
        parts.len() + 1,
    )))
}

#[pyfunction]
pub(super) fn takeout_filenames<'py>(
    rows: &List<'py>,
    extensions: &Dict<'py>,
    out: Dict<'py>,
) -> PyResult<Dict<'py>> {
    for row in rows {
        let id = row.get_item("id")?;
        let ext = extensions
            .get_item(row.get_item("mime")?)?
            .map(|s| s.extract::<String>())
            .transpose()?
            .unwrap_or_else(|| ".bin".to_owned());
        out.set_item(&id, format!("files/{id}{ext}"))?;
    }
    Ok(out)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(active_accounts, m)?)?;
    m.add_function(wrap_pyfunction!(history_queries, m)?)?;
    m.add_function(wrap_pyfunction!(visible_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(job_results, m)?)?;
    m.add_function(wrap_pyfunction!(trash_query, m)?)?;
    m.add_function(wrap_pyfunction!(storage_queries, m)?)?;
    m.add_function(wrap_pyfunction!(takeout_media_query, m)?)?;
    m.add_function(wrap_pyfunction!(takeout_filenames, m)?)?;
    Ok(())
}
