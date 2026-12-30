//! Параметры запросов «Знаний». Доступ, чтение SQLite и транзакции остаются в службе.
use crate::agent_json::json_encode;
use crate::knowledge_tasks::deadline_keys;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::collections::HashSet;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);
type Vectors<'py> = (String, String, List<'py>);
type Associations<'py> = (List<'py>, Vec<(Value<'py>, Value<'py>)>);

fn json_ids<'py>(ids: &Value<'py>) -> PyResult<Value<'py>> {
    let list = PyList::empty(ids.py());
    list.call_method1("extend", (ids,))?;
    json_encode(list.as_any(), true, true, false, None, None)
}

#[pyfunction]
pub(crate) fn knowledge_bases_query<'py>(
    uid: i64,
    admin: bool,
    mode: &str,
    ids: &Value<'py>,
) -> PyResult<Query<'py>> {
    let py = ids.py();
    let args = PyList::new(py, [uid])?;
    let clause = if admin {
        "b.deleted IS NULL AND (b.user_id = ? OR b.user_id IS NULL)"
    } else {
        args.append(uid)?;
        concat!(
            "b.deleted IS NULL AND (b.user_id = ? OR (b.user_id IS NULL AND ",
            "(NOT EXISTS (SELECT 1 FROM kb_rules r WHERE r.kb_id = b.id) OR EXISTS (SELECT 1 FROM kb_rules r",
            " JOIN access_group_members m ON m.group_id = r.group_id WHERE r.kb_id = b.id AND m.user_id = ?))))"
        )
    };
    let sql = match mode {
        "visible" => {
            args.insert(0, json_ids(ids)?)?;
            format!(
                "SELECT b.id FROM knowledge_bases b WHERE b.id IN (SELECT value FROM json_each(?)) AND {clause}"
            )
        }
        "all" => format!(
            "SELECT b.* FROM knowledge_bases b WHERE {clause} ORDER BY b.user_id IS NULL, b.created, b.rowid"
        ),
        "any" => format!("SELECT 1 FROM knowledge_bases b WHERE {clause} LIMIT 1"),
        _ => return Err(PyValueError::new_err("mode")),
    };
    Ok((sql, args))
}

#[pyfunction]
pub(crate) fn knowledge_scope_query<'py>(
    uid: i64,
    visible: &List<'py>,
    attachments: &Value<'py>,
) -> PyResult<Query<'py>> {
    let mut sql = Vec::new();
    let args = PyList::empty(attachments.py());
    if !visible.is_empty() {
        sql.push("SELECT id, name FROM kb_documents WHERE deleted IS NULL AND kb_id IN (SELECT value FROM json_each(?))");
        args.append(json_encode(
            visible.as_any(),
            true,
            true,
            false,
            None,
            None,
        )?)?;
    }
    if attachments.is_truthy()? {
        sql.push("SELECT id, name FROM kb_documents WHERE deleted IS NULL AND user_id = ? AND attachment_id IN (SELECT value FROM json_each(?))");
        args.append(uid)?;
        args.append(json_ids(attachments)?)?;
    }
    Ok((sql.join(" UNION ALL "), args))
}

#[pyfunction]
pub(crate) fn knowledge_search_queries<'py>(
    r#match: &str,
    docs: &Value<'py>,
    limit: usize,
) -> PyResult<(Option<Query<'py>>, Vectors<'py>)> {
    let py = docs.py();
    let ids = json_ids(docs)?;
    let words = if r#match.is_empty() {
        None
    } else {
        let args = PyList::new(py, [r#match])?;
        args.append(&ids)?;
        args.append(limit)?;
        Some((concat!("SELECT c.id FROM kb_fts JOIN kb_chunks c ON c.id = kb_fts.rowid WHERE kb_fts MATCH ?",
                       " AND c.doc_id IN (SELECT value FROM json_each(?)) ORDER BY bm25(kb_fts) LIMIT ?").to_owned(),args))
    };
    let filter =
        " FROM kb_chunks WHERE vector IS NOT NULL AND doc_id IN (SELECT value FROM json_each(?))";
    Ok((
        words,
        (
            format!("SELECT 1{filter} LIMIT 1"),
            format!("SELECT id,vector{filter}"),
            PyList::new(py, [ids])?,
        ),
    ))
}

#[pyfunction]
pub(crate) fn knowledge_quota(
    usage: (u64, u64, u64),
    limits: (u64, u64, u64),
    text: &Value<'_>,
    original: &Value<'_>,
    secrets: &Value<'_>,
) -> PyResult<bool> {
    let (count, chars, size) = usage;
    let (docs_max, chars_max, originals_max) = limits;
    let hidden = if secrets.is_truthy()? {
        secrets.len()?
    } else {
        0
    };
    Ok(count >= docs_max
        || chars.saturating_add(text.len()? as u64) > chars_max
        || size
            .saturating_add(original.len()? as u64)
            .saturating_add(hidden as u64)
            > originals_max)
}

fn associations<'py>(parent: &Value<'py>, keys: List<'py>) -> Associations<'py> {
    let rows = keys.iter().map(|k| (parent.clone(), k)).collect();
    (keys, rows)
}

#[pyfunction]
fn knowledge_groups<'py>(
    kb_id: &Value<'py>,
    groups: &Value<'py>,
    registered: &Value<'py>,
) -> PyResult<Associations<'py>> {
    checked_groups(kb_id, groups, |keys| registered.call1((keys,)))
}

pub(super) fn checked_groups<'py>(
    kb_id: &Value<'py>,
    groups: &Value<'py>,
    registered: impl FnOnce(&List<'py>) -> PyResult<Value<'py>>,
) -> PyResult<Associations<'py>> {
    let py = groups.py();
    if groups.is_none() {
        return Ok(associations(kb_id, PyList::empty(py)));
    }
    let wanted = PySet::empty(py)?;
    for g in groups.try_iter()? {
        wanted.add(g?)?
    }
    if wanted.is_empty() {
        return Err(PyValueError::new_err("выберите хотя бы одну группу"));
    }
    let keys = PyList::empty(py);
    keys.call_method1("extend", (&wanted,))?;
    keys.sort()?;
    let known = PySet::empty(py)?;
    for row in registered(&keys)?.try_iter()? {
        known.add(row?.get_item(0)?)?
    }
    if !known.eq(&wanted)? {
        return Err(PyValueError::new_err("такой группы нет"));
    }
    Ok(associations(kb_id, keys))
}

#[pyfunction]
pub(super) fn knowledge_chat_bases<'py>(
    chat_id: &Value<'py>,
    ids: &Value<'py>,
) -> PyResult<Associations<'py>> {
    let keys = PyDict::new(ids.py());
    for id in ids.try_iter()? {
        keys.set_item(id?, ids.py().None())?;
    }
    Ok(associations(chat_id, keys.keys()))
}

#[pyfunction]
pub(super) fn knowledge_filter<'py>(
    opts: &Value<'py>,
    docs: &Value<'py>,
    dates: &Value<'py>,
    candidates: usize,
) -> PyResult<(Dict<'py>, usize, Option<usize>)> {
    let id = opts.getattr("document_id")?;
    let subset = PyDict::new(opts.py());
    if id.is_truthy()? {
        if !dates.contains(&id)? {
            return Err(PyValueError::new_err(()));
        }
        subset.set_item(&id, docs.get_item(&id)?)?;
        return Ok((subset, 1, None));
    }
    for k in dates.try_iter()? {
        let k = k?;
        subset.set_item(&k, docs.get_item(&k)?)?;
    }
    let recent = opts.getattr("recent")?.is_truthy()?;
    let limit = opts.getattr("limit")?.extract()?;
    Ok((
        subset,
        if recent { candidates } else { limit },
        recent.then_some(limit),
    ))
}

#[pyfunction]
pub(crate) fn knowledge_reveal<'py>(
    values: &Value<'py>,
    number: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (Ok(values), Ok(n)) = (values.cast::<PyList>(), number.extract::<usize>()) else {
        return Ok(None);
    };
    if n > 0 && n <= values.len() {
        let v = values.get_item(n - 1)?;
        if v.is_instance_of::<PyString>() {
            return Ok(Some(obj!(values.py(),"value"=>v,"seconds"=>120)));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(crate) fn knowledge_full<'py>(
    name: &Value<'py>,
    text: &Value<'py>,
    row: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let found = row.is_truthy()?;
    let original = found && row.get_item(0)?.is_truthy()?;
    Ok(obj!(name.py(),"name"=>name,"text"=>text,"original"=>original,"masked"=>found&&!original))
}

#[pyfunction]
pub(crate) fn knowledge_reference<'a>(
    reference: &'a str,
    n: &Value<'_>,
) -> PyResult<Option<(&'a str, &'a str)>> {
    Ok(if n.ge(1)? {
        reference
            .split_once(':')
            .filter(|(_, hash)| hash.chars().count() == 64)
    } else {
        None
    })
}

#[pyfunction]
pub(crate) fn knowledge_hit_ids(hits: &Value<'_>) -> PyResult<Vec<String>> {
    let mut ids = Vec::new();
    let mut seen = HashSet::new();
    for h in hits.try_iter()? {
        let id = h?.getattr("doc_id")?.extract::<String>()?;
        if seen.insert(id.clone()) {
            ids.push(id)
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(crate) fn deadline_query<'py>(
    py: Python<'py>,
    uid: i64,
    doc_id: &str,
    key: &str,
    shared: bool,
    done: bool,
) -> PyResult<Query<'py>> {
    let args = PyList::empty(py);
    if done || !shared {
        args.append(uid)?
    }
    args.append(doc_id)?;
    args.append(if shared {
        format!("shared:{key}")
    } else {
        key.to_owned()
    })?;
    let sql = if done {
        "INSERT OR IGNORE INTO kb_completed(user_id,doc_id,item) VALUES(?,?,?)"
    } else if shared {
        "DELETE FROM kb_completed WHERE doc_id=? AND item=?"
    } else {
        "DELETE FROM kb_completed WHERE user_id=? AND doc_id=? AND item=?"
    };
    Ok((sql.to_owned(), args))
}

#[pyfunction]
pub(crate) fn deadline_lookup<'py>(
    py: Python<'py>,
    uid: i64,
    mode: &str,
    shared: bool,
) -> PyResult<Option<Query<'py>>> {
    if mode != "deadlines" {
        return Ok(None);
    }
    Ok(Some(if shared {
        (
            "SELECT doc_id,substr(item,8) FROM kb_completed WHERE item LIKE 'shared:%'".to_owned(),
            PyList::empty(py),
        )
    } else {
        (
            "SELECT doc_id,item FROM kb_completed WHERE user_id=?".to_owned(),
            PyList::new(py, [uid])?,
        )
    }))
}

#[pyfunction]
pub(super) fn lookup_finish<'py>(
    result: &Value<'py>,
    mode: &str,
    admin: bool,
    cache: &Dict<'py>,
    maximum: usize,
) -> PyResult<Value<'py>> {
    if result.is_instance_of::<PyDict>() {
        if mode == "deadlines" {
            let pairs = PyList::empty(result.py());
            for item in result.get_item("items")?.try_iter()? {
                let item = item?;
                pairs.append((item.get_item("id")?, item.get_item("key")?))?;
            }
            deadline_keys(cache, pairs.as_any(), maximum)?;
        }
        result.set_item("may_mark_shared", admin)?;
    }
    Ok(result.clone())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_bases_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_scope_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_search_queries, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_quota, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_groups, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_chat_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_filter, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_reveal, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_full, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_reference, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_hit_ids, m)?)?;
    m.add_function(wrap_pyfunction!(deadline_query, m)?)?;
    m.add_function(wrap_pyfunction!(deadline_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_finish, m)?)?;
    Ok(())
}
