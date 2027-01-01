//! Память диалогов, сведения о контексте модели, доступ к векторам и фрагментам.
use crate::agent_json::default_json;
use crate::knowledge::fuse;
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Query<'py> = (String, List<'py>);

#[pyfunction]
pub(crate) fn chat_window_result<'py>(
    manual: &Value<'py>,
    fallback: &Value<'py>,
    listed: &Value<'py>,
    read: bool,
    rotating: bool,
    known: &Value<'py>,
) -> PyResult<(Value<'py>, bool)> {
    if !listed.is_none() {
        let value = if !manual.is_none() && manual.lt(listed)? {
            manual
        } else {
            listed
        };
        return Ok((
            value.clone(),
            known.is_none() || !known.get_item(0)?.eq(listed)?,
        ));
    }
    // У сменного развёртывания под тем же алиасом окно может быть меньше.
    if rotating {
        return Ok((
            if manual.is_none() {
                fallback.clone()
            } else {
                manual.clone()
            },
            false,
        ));
    }
    if !read && !known.is_none() {
        let value = known.get_item(0)?;
        if !value.is_none() {
            return Ok((value, false));
        }
    }
    Ok((fallback.clone(), false))
}

#[pyfunction]
pub(super) fn chat_window_store<'py>(
    cache: &Dict<'py>,
    key: &Value<'py>,
    model: &Value<'py>,
    lengths: &Value<'py>,
    retry: bool,
    maximum: usize,
    now: &Value<'py>,
) -> PyResult<(bool, Option<Value<'py>>)> {
    if !lengths.is_none() || retry {
        while cache.len() >= maximum {
            let Some((old, _)) = cache.iter().next() else {
                break;
            };
            cache.del_item(old)?;
        }
        cache.set_item(key, (now.call0()?, lengths))?;
    }
    if lengths.is_none() {
        return Ok((false, None));
    }
    Ok((true, lengths.cast::<PyDict>()?.get_item(model)?))
}

#[pyfunction]
pub(crate) fn chat_fact_write<'py>(
    cid: &Value<'py>,
    model: &Value<'py>,
    now: &Value<'py>,
    value: Value<'py>,
    ratio: Option<(Value<'py>, f64)>,
) -> PyResult<Value<'py>> {
    let (column, updated) = if let Some((row, blend)) = ratio {
        let observed = if !row.is_none() && !row.get_item(0)?.is_none() {
            let old = row.get_item(0)?.extract::<f64>()?;
            (old + blend * (value.extract::<f64>()? - old))
                .into_pyobject(cid.py())?
                .into_any()
        } else {
            value
        };
        ("ratio", observed)
    } else {
        ("window", value)
    };
    let sql = format!(
        "INSERT INTO model_facts(connection_id, model, {column}, updated) VALUES (?, ?, ?, ?) \
        ON CONFLICT(connection_id, model) DO UPDATE SET {column} = excluded.{column}, updated = excluded.updated"
    );
    Ok((sql, (cid, model, updated, now))
        .into_pyobject(cid.py())?
        .into_any())
}

fn memory<'py>(uid: &Value<'py>, project: &Value<'py>) -> (&'static str, &'static str, Value<'py>) {
    if project.is_none() {
        ("user_memory", "user_id", uid.clone())
    } else {
        ("chat_project_memory", "project_id", project.clone())
    }
}

#[pyfunction]
pub(crate) fn chat_memory_query<'py>(
    uid: &Value<'py>,
    project: &Value<'py>,
    operation: &str,
) -> PyResult<Value<'py>> {
    let py = uid.py();
    let (table, column, scope) = memory(uid, project);
    let (fields, order) = match operation {
        "enabled" if project.is_none() => {
            return Ok(("SELECT memory_on FROM users WHERE id = ?", (uid,))
                .into_pyobject(py)?
                .into_any());
        }
        "enabled" => {
            return Ok((
                "SELECT memory_on FROM chat_projects WHERE user_id = ? AND id = ?",
                (uid, project),
            )
                .into_pyobject(py)?
                .into_any());
        }
        "list" => (
            "id, text_enc, created",
            " ORDER BY created DESC, rowid DESC",
        ),
        "ids" => ("id", ""),
        "count" => ("COUNT(*)", ""),
        _ => return Err(PyKeyError::new_err(operation.to_owned())),
    };
    Ok((
        format!("SELECT {fields} FROM {table} WHERE {column} = ?{order}"),
        (scope,),
    )
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
pub(crate) fn chat_memory_write<'py>(
    uid: &Value<'py>,
    project: &Value<'py>,
    item: &Value<'py>,
    entry: Option<(Value<'py>, Value<'py>)>,
) -> PyResult<Value<'py>> {
    let (table, column, scope) = memory(uid, project);
    let py = uid.py();
    if let Some((encrypted, created)) = entry {
        Ok((
            format!("INSERT INTO {table}(id, {column}, text_enc, created) VALUES (?, ?, ?, ?)"),
            (item, scope, encrypted, created),
        )
            .into_pyobject(py)?
            .into_any())
    } else {
        Ok((
            format!("DELETE FROM {table} WHERE id = ? AND {column} = ?"),
            (item, scope),
        )
            .into_pyobject(py)?
            .into_any())
    }
}

#[pyfunction]
pub(crate) fn chat_memory_items<'py>(
    rows: &Value<'py>,
    decrypt: &Value<'py>,
    invalid: &Value<'py>,
    unreadable: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let text = match decrypt.call1((row.get_item("text_enc")?,)) {
            Ok(text) => text,
            Err(e) if e.matches(py, invalid)? => unreadable.clone(),
            Err(e) => return Err(e),
        };
        out.append(
            obj!(py,"id"=>row.get_item("id")?,"text"=>text,"created"=>row.get_item("created")?),
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn knowledge_private(
    row: &Value<'_>,
    routed: &Value<'_>,
    protected: &Value<'_>,
) -> PyResult<bool> {
    Ok(row.is_truthy()?
        && row.get_item("attachment_id")?.is_truthy()?
        && (row.get_item("protected_used")?.is_truthy()?
            || routed
                .call1((row.get_item("attachment_id")?,))?
                .is_truthy()?
            || protected
                .call1((row.get_item("user_id")?, row.get_item("media_id")?))?
                .is_truthy()?))
}

#[pyfunction]
pub(super) fn knowledge_vector_access(
    conn: &Value<'_>,
    protected: &Value<'_>,
    active: &Value<'_>,
    trusted: &Value<'_>,
) -> PyResult<bool> {
    if !protected.is_truthy()? && (conn.is_none() || !conn.getattr("routed")?.is_truthy()?) {
        return Ok(true);
    }
    let source = active.call0()?;
    Ok(source.is_none() || trusted.call1((source.get_item(1)?,))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn knowledge_source_ready(
    conn: &Value<'_>,
    internal: &Value<'_>,
    blocked: &Value<'_>,
    trusted: &Value<'_>,
) -> PyResult<bool> {
    Ok(!conn.is_none()
        && conn.getattr("proxied")?.is_truthy()?
        && !blocked.call1((conn,))?.is_truthy()?
        && (!internal.is_truthy()? || trusted.call1((conn,))?.is_truthy()?))
}

type Original<'py> = (Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(crate) fn knowledge_document_writes<'py>(
    doc: &Value<'py>,
    parent: &Value<'py>,
    uid: &Value<'py>,
    name: &Value<'py>,
    text: &Value<'py>,
    now: &Value<'py>,
    original: Option<Original<'py>>,
) -> PyResult<List<'py>> {
    let writes = PyList::empty(doc.py());
    let column = if original.is_some() {
        "kb_id"
    } else {
        "attachment_id"
    };
    writes.append((
        format!(
            "INSERT INTO kb_documents(id, {column}, user_id, name, chars, state, created) \
        VALUES (?, ?, ?, ?, ?, 'queued', ?)"
        ),
        (doc, parent, uid, name, text.len()?, now),
    ))?;
    if let Some((data, secrets, size)) = original {
        writes.append((
            "INSERT INTO kb_originals(doc_id,original,secrets,size) VALUES (?,?,?,?)",
            (doc, data, secrets, size),
        ))?;
    }
    Ok(writes)
}

#[pyfunction]
pub(crate) fn knowledge_quota_query<'py>(
    owner: Value<'py>,
) -> (&'static str, (Value<'py>, Value<'py>)) {
    (
        "SELECT count(*), coalesce(sum(chars), 0), \
        (SELECT coalesce(sum(length(o.original) + coalesce(length(o.secrets),0)),0) \
        FROM kb_originals o JOIN kb_documents d ON o.doc_id=d.id WHERE d.user_id=?) \
        FROM kb_documents WHERE user_id = ? AND kb_id IS NOT NULL",
        (owner.clone(), owner),
    )
}

#[pyfunction]
pub(crate) fn knowledge_linked<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        out.set_item(row.get_item("attachment_id")?, row.get_item("id")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn knowledge_chunk_query<'py>(
    uid: &Value<'py>,
    chat: &Value<'py>,
    doc: &Value<'py>,
    n: &Value<'py>,
    visible: &Value<'py>,
) -> PyResult<Option<Query<'py>>> {
    if doc.is_none() {
        return Ok(None);
    }
    let mut sql = String::from("SELECT text FROM kb_chunks WHERE doc_id = ? AND n = ?");
    let args = PyList::new(doc.py(), [doc.get_item("id")?, n.clone()])?;
    let kb = doc.get_item("kb_id")?;
    if !kb.is_none() {
        if !visible
            .call1((uid, PyList::new(doc.py(), [kb])?))?
            .is_truthy()?
        {
            return Ok(None);
        }
    } else if !doc.get_item("user_id")?.eq(uid)? {
        return Ok(None);
    } else {
        sql.push_str(" AND EXISTS (SELECT 1 FROM attachments a JOIN messages m ON m.id = a.message_id WHERE a.id = ? AND m.chat_id = ?)");
        args.append(doc.get_item("attachment_id")?)?;
        args.append(chat)?;
    }
    Ok(Some((sql, args)))
}

type JsonQuery<'py> = (&'static str, (Value<'py>,));

#[pyfunction]
pub(crate) fn knowledge_ranked_query<'py>(
    py: Python<'py>,
    words: Vec<i64>,
    similar: Vec<i64>,
    k: u32,
    maximum: usize,
) -> PyResult<Option<(Dict<'py>, JsonQuery<'py>)>> {
    let best = PyDict::new(py);
    for (id, score) in fuse(vec![words, similar], k, maximum) {
        best.set_item(id, score)?;
    }
    if best.is_empty() {
        return Ok(None);
    }
    let sql =
        "SELECT id, doc_id, n, text FROM kb_chunks WHERE id IN (SELECT value FROM json_each(?))";
    let ids = default_json(&best.keys())?;
    Ok(Some((best, (sql, (ids,)))))
}

#[pyfunction]
pub(super) fn knowledge_intro_query<'py>(docs: &Dict<'py>) -> PyResult<JsonQuery<'py>> {
    Ok((
        "SELECT id,created,(SELECT substr(text,1,500) FROM kb_chunks c \
        WHERE c.doc_id=d.id AND n=1) AS intro FROM kb_documents d \
        WHERE id IN (SELECT value FROM json_each(?))",
        (default_json(&docs.keys())?,),
    ))
}

#[pyfunction]
fn knowledge_deadline(rows: &Value<'_>, key: &Value<'_>) -> PyResult<bool> {
    for row in rows.try_iter()? {
        if row?.get_item("key")?.eq(key)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn knowledge_verify_bases(
    uid: &Value<'_>,
    bases: &Value<'_>,
    visible: &Value<'_>,
) -> PyResult<bool> {
    let ids = PyList::empty(uid.py());
    for base in bases.try_iter()? {
        ids.append(base?.get_item("id")?)?;
    }
    ids.as_any().eq(visible.call1((uid, &ids))?)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_window_result, m)?)?;
    m.add_function(wrap_pyfunction!(chat_window_store, m)?)?;
    m.add_function(wrap_pyfunction!(chat_fact_write, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_query, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_write, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_items, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_private, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_vector_access, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_source_ready, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_document_writes, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_quota_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_linked, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_chunk_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_ranked_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_intro_query, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_deadline, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_verify_bases, m)?)?;
    Ok(())
}
