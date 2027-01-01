//! Хранилище знаний и личной памяти. После ожидания векторов источник проверяется повторно.
use crate::agent_json::default_json;
use crate::conversation::memory_entry;
use crate::knowledge_context::{
    chat_memory_query, chat_memory_write, knowledge_chunk_query, knowledge_document_writes,
    knowledge_ranked_query,
};
use crate::knowledge_queries::{
    knowledge_hit_ids, knowledge_reference, knowledge_scope_query, knowledge_search_queries,
};
use crate::knowledge_tasks::{
    knowledge_attached, knowledge_complete, knowledge_rows, knowledge_vectors,
};
use crate::knowledge_view::{knowledge_base, knowledge_candidates, knowledge_documents};
use crate::retrieval::hit_references;
use crate::sqlite::{Db, Obj, apply};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Vectors<'py> = (String, String, List<'py>);
type Ranked<'py> = Vec<(Obj<'py>, f64)>;

#[pyfunction]
pub(super) fn chat_memory_save<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    project: &Obj<'py>,
    raw: &str,
    limits: (usize, usize),
    handlers: Triple<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (size, maximum) = limits;
    let (new_id, encrypt, now) = handlers;
    let Some(text) = memory_entry(raw, size) else {
        return Ok(None);
    };
    let count = chat_memory_query(uid, project, "count")?;
    let row = db
        .call_method1("execute", count.cast_into::<PyTuple>()?)?
        .call_method0("fetchone")?;
    if row.get_item(0)?.ge(maximum)? {
        return Ok(Some(PyBool::new(db.py(), false).to_owned().into_any()));
    }
    let id = new_id.call0()?;
    let write = chat_memory_write(
        uid,
        project,
        &id,
        Some((encrypt.call1((text,))?, now.call0()?)),
    )?;
    db.call_method1("execute", write.cast_into::<PyTuple>()?)?;
    Ok(Some(id))
}

#[pyfunction]
pub(super) fn knowledge_change_source<'py>(
    db: &Obj<'py>,
    key: &str,
    value: &Obj<'py>,
    rebuild: bool,
    update: &str,
) -> PyResult<Option<i64>> {
    let raw = if value.is_truthy()? {
        default_json(value)?
    } else {
        "".into_pyobject(db.py())?.into_any()
    };
    db.run("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",(key,raw))?;
    if !rebuild {
        return Ok(None);
    }
    db.run("UPDATE kb_chunks SET vector = NULL", ())?;
    Ok(Some(db.run(update, ())?.getattr("rowcount")?.extract()?))
}

#[pyfunction]
pub(super) fn knowledge_store_index<'py>(
    db: &Obj<'py>,
    doc: &str,
    text: &str,
    size: (usize, usize),
    vectors: bool,
    source: &Obj<'py>,
) -> PyResult<(usize, bool)> {
    let rows = knowledge_rows(db.py(), doc, text, size.0, size.1)?;
    let count = rows.len();
    db.batch(
        "INSERT INTO kb_chunks(doc_id, n, text) VALUES (?, ?, ?)",
        rows,
    )?;
    let queued = vectors && !source.call0()?.is_none();
    db.run(
        "UPDATE kb_documents SET state = ? WHERE id = ?",
        (if queued { "queued" } else { "ready" }, doc),
    )?;
    Ok((count, queued))
}

#[pyfunction]
pub(super) fn knowledge_store_document<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    parent: &Obj<'py>,
    uid: &Obj<'py>,
    fields: (Obj<'py>, Obj<'py>, Obj<'py>, bool),
    source: Option<Triple<'py>>,
    index: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (name, text, now, vectors) = fields;
    apply(
        db,
        knowledge_document_writes(doc, parent, uid, &name, &text, &now, source)?,
    )?;
    index.call1((doc, text, vectors))
}

#[pyfunction]
pub(super) fn knowledge_check_index<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    size: usize,
    overlap: usize,
) -> PyResult<bool> {
    let row = db.one(
        "SELECT d.chars, count(c.id), min(c.n), max(c.n) FROM kb_documents d \
                    LEFT JOIN kb_chunks c ON c.doc_id = d.id WHERE d.id = ? GROUP BY d.id",
        (doc,),
    )?;
    knowledge_complete(&row, size, overlap)
}

#[pyfunction]
pub(super) fn knowledge_next_batch<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    active: &str,
    limit: usize,
    source: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if db.one(active, (doc,))?.is_none() {
        return Ok(None);
    }
    let found = source.call0()?;
    let py = db.py();
    if found.is_none() {
        return Ok(Some(PyBool::new(py, false).to_owned().into_any()));
    }
    let rows = db.all(
        "SELECT id, text FROM kb_chunks WHERE doc_id = ? AND vector IS NULL ORDER BY n LIMIT ?",
        (doc, limit),
    )?;
    if !rows.is_truthy()? {
        db.run(
            "UPDATE kb_documents SET state = 'ready' WHERE id = ?",
            (doc,),
        )?;
        return Ok(None);
    }
    let texts = PyList::empty(py);
    for row in rows.try_iter()? {
        texts.append(row?.get_item("text")?)?;
    }
    Ok(Some(
        (found.get_item(0)?, rows, texts)
            .into_pyobject(py)?
            .into_any(),
    ))
}

#[pyfunction]
pub(super) fn knowledge_commit_batch<'py>(
    db: &Obj<'py>,
    found: &Obj<'py>,
    rows: &List<'py>,
    vectors: &List<'py>,
    source: &Obj<'py>,
) -> PyResult<bool> {
    let latest = source.call0()?;
    if latest.is_none() {
        return Ok(false);
    }
    if latest.get_item(0)?.eq(found)? {
        db.batch(
            "UPDATE kb_chunks SET vector = ? WHERE id = ?",
            knowledge_vectors(rows, vectors)?,
        )?;
    }
    Ok(true)
}

// По одному запросу на документы и на правила для всех видимых баз.
// Порядок баз задаёт исходная выборка, порядок документов — дата и rowid.
#[pyfunction]
pub(crate) fn knowledge_catalog<'py>(
    db: &Obj<'py>,
    bases: &Obj<'py>,
    groups: bool,
) -> PyResult<List<'py>> {
    let py = db.py();
    let result = PyList::empty(py);
    let docs = PyDict::new(py);
    let rules = PyDict::new(py);
    let rows = PyList::empty(py);
    for row in bases.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        docs.set_item(&id, PyList::empty(py))?;
        if groups {
            rules.set_item(&id, PyList::empty(py))?;
        }
        rows.append(row)?;
    }
    if rows.is_empty() {
        return Ok(result);
    }
    let ids = default_json(&docs.keys())?;
    let files=db.run("SELECT kb_id, id, name, chars, state, created FROM kb_documents \
                      WHERE kb_id IN (SELECT value FROM json_each(?)) AND deleted IS NULL ORDER BY created, rowid",(&ids,))?;
    for file in files.try_iter()? {
        let file = file?;
        docs.as_any()
            .get_item(file.get_item("kb_id")?)?
            .cast::<PyList>()?
            .append(file)?;
    }
    if groups {
        let records=db.run("SELECT group_id, kb_id FROM kb_rules WHERE kb_id IN (SELECT value FROM json_each(?)) ORDER BY group_id",(ids,))?;
        for entry in records.try_iter()? {
            let entry = entry?;
            rules
                .as_any()
                .get_item(entry.get_item("kb_id")?)?
                .cast::<PyList>()?
                .append(entry)?;
        }
    }
    for row in rows {
        let id = row.get_item("id")?;
        let documents = knowledge_documents(&docs.as_any().get_item(&id)?)?;
        let permissions = rules
            .get_item(&id)?
            .unwrap_or_else(|| py.None().into_bound(py));
        result.append(knowledge_base(
            &row,
            PyList::new(py, documents)?.as_any(),
            &permissions,
        )?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn knowledge_linked_bases<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    visible: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let ids = PyList::empty(db.py());
    let rows = db.run(
        "SELECT kb_id FROM chat_kbs WHERE chat_id = ? ORDER BY rowid",
        (chat,),
    )?;
    for row in rows.try_iter()? {
        ids.append(row?.get_item(0)?)?;
    }
    if ids.is_empty() {
        Ok(ids.into_any())
    } else {
        visible.call1((uid, ids))
    }
}

fn mapping<'py>(db: &Obj<'py>, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<Dict<'py>> {
    let pairs = PyDict::new(db.py());
    if !sql.is_empty() {
        for pair in db.run(sql, args)?.try_iter()? {
            let pair = pair?;
            pairs.set_item(pair.get_item(0)?, pair.get_item(1)?)?;
        }
    }
    Ok(pairs)
}

#[pyfunction]
pub(super) fn knowledge_load_scope<'py>(
    db: &Obj<'py>,
    uid: i64,
    kbs: &Obj<'py>,
    files: &Obj<'py>,
    visible: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let allowed = if kbs.is_truthy()? {
        visible.call1((uid, kbs))?.cast_into::<PyList>()?
    } else {
        PyList::empty(db.py())
    };
    let (sql, args) = knowledge_scope_query(uid, &allowed, files)?;
    mapping(db, &sql, args)
}

#[pyfunction]
pub(super) fn knowledge_search_words<'py>(
    db: &Obj<'py>,
    pattern: &str,
    docs: &Obj<'py>,
    limit: usize,
) -> PyResult<(Vec<i64>, Vectors<'py>)> {
    let (bm25, queries) = knowledge_search_queries(pattern, docs, limit)?;
    let mut ids = Vec::new();
    if let Some((sql, args)) = bm25 {
        for row in db.run(&sql, args)?.try_iter()? {
            ids.push(row?.get_item(0)?.extract()?);
        }
    }
    Ok((ids, queries))
}

#[pyfunction]
pub(crate) fn knowledge_load_ranked<'py>(
    db: &Obj<'py>,
    words: Vec<i64>,
    similar: Vec<i64>,
    k: u32,
    maximum: usize,
) -> PyResult<Option<Ranked<'py>>> {
    let Some((best, (sql, args))) = knowledge_ranked_query(db.py(), words, similar, k, maximum)?
    else {
        return Ok(None);
    };
    Ok(Some(knowledge_candidates(&best, &db.run(sql, args)?)?))
}

#[pyfunction]
pub(super) fn knowledge_citations<'py>(
    db: &Obj<'py>,
    hits: &Obj<'py>,
    digest: &Obj<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    if !hits.is_truthy()? {
        return Ok(Vec::new());
    }
    let ids = default_json(PyList::new(db.py(), knowledge_hit_ids(hits)?)?.as_any())?;
    let attachments = mapping(
        db,
        "SELECT id, attachment_id FROM kb_documents WHERE attachment_id IS NOT NULL \
                                  AND id IN (SELECT value FROM json_each(?))",
        (ids,),
    )?;
    hit_references(hits, &attachments, digest)
}

#[pyfunction]
pub(super) fn knowledge_read_chunk<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    doc_id: &str,
    n: &Bound<'py, PyInt>,
    visible: &Obj<'py>,
    size: (usize, usize),
) -> PyResult<Option<Dict<'py>>> {
    if let Some(reference) = doc_id.strip_prefix("attachment:") {
        let Some((att_id, digest)) = knowledge_reference(reference, n)? else {
            return Ok(None);
        };
        let row = db.one(
            "SELECT a.name, a.text FROM attachments a JOIN messages m ON m.id = a.message_id \
                         WHERE a.id = ? AND a.user_id = ? AND m.chat_id = ?",
            (att_id, uid, chat),
        )?;
        return knowledge_attached(&row, n, digest, size.0, size.1);
    }
    let doc = db.one(
        "SELECT id, kb_id, attachment_id, user_id, name FROM kb_documents \
                    WHERE id = ? AND deleted IS NULL",
        (doc_id,),
    )?;
    let Some((sql, args)) = knowledge_chunk_query(uid, chat, &doc, n, visible)? else {
        return Ok(None);
    };
    let row = db.one(&sql, args)?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some(
        obj!(db.py(),"doc"=>doc.get_item("name")?,"n"=>n,"text"=>row.get_item("text")?),
    ))
}

#[pyfunction]
pub(super) fn knowledge_create_base<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    name: &Obj<'py>,
    maximum: usize,
    new_id: &Obj<'py>,
    normalize: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !owner.is_none()
        && db
            .one(
                "SELECT count(*) FROM knowledge_bases WHERE user_id = ?",
                (owner,),
            )?
            .get_item(0)?
            .ge(maximum)?
    {
        return Ok(None);
    }
    let id = new_id.call0()?;
    db.run(
        "INSERT INTO knowledge_bases(id, user_id, name, created) VALUES (?, ?, ?, ?)",
        (&id, owner, normalize.call1((name,))?, now.call0()?),
    )?;
    Ok(Some(db.one(
        "SELECT * FROM knowledge_bases WHERE id = ?",
        (id,),
    )?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_memory_save, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_change_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_store_index, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_store_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_check_index, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_next_batch, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_commit_batch, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_linked_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_load_scope, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_search_words, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_load_ranked, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_citations, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_read_chunk, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_create_base, m)?)?;
    Ok(())
}
