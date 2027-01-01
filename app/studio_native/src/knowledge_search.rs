//! Личный и общий каталог знаний, очередь эмбеддингов, ранжирование и отметки сроков.
use crate::document_queries::{knowledge_document_query, knowledge_index_queries};
use crate::evidence::record_page_by;
use crate::knowledge::nearest;
use crate::knowledge_index::knowledge_attachment_index;
use crate::knowledge_ingest::knowledge_indexed_text;
use crate::knowledge_material::knowledge_is_shared;
use crate::knowledge_queries::{deadline_lookup, deadline_query, knowledge_bases_query};
use crate::knowledge_store::{knowledge_catalog, knowledge_load_ranked};
use crate::knowledge_tasks::knowledge_rerank;
use crate::knowledge_view::{knowledge_documents, knowledge_visible};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type VectorQueries<'py> = (String, String, List<'py>);
type Ranked<'py> = Option<(List<'py>, Option<List<'py>>)>;

#[pyfunction]
pub(super) fn knowledge_worker_next<'py>(db: &Obj<'py>) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let queries = knowledge_index_queries(db.py())?;
    let sql = queries.as_any().get_item("next")?;
    let row = db.one(sql.extract()?, ())?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some((row.get_item("id")?, row.get_item("user_id")?)))
}

#[pyfunction]
pub(super) fn knowledge_queue_missing<'py>(
    db: &Obj<'py>,
    source: &Obj<'py>,
    kick: &Obj<'py>,
) -> PyResult<()> {
    if !source.call0()?.is_none() {
        let sql = knowledge_index_queries(db.py())?
            .as_any()
            .get_item("missing")?;
        if db
            .run(sql.extract()?, ())?
            .getattr("rowcount")?
            .is_truthy()?
        {
            kick.call0()?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn knowledge_visible_ids<'py>(
    db: &Obj<'py>,
    uid: i64,
    admin: bool,
    ids: &Obj<'py>,
) -> PyResult<Vec<Obj<'py>>> {
    let (sql, args) = knowledge_bases_query(uid, admin, "visible", ids)?;
    knowledge_visible(ids, &db.run(&sql, args)?)
}

#[pyfunction]
pub(super) fn knowledge_owner_bases<'py>(
    db: &Obj<'py>,
    uid: i64,
    admin: bool,
) -> PyResult<List<'py>> {
    let (sql, args) =
        knowledge_bases_query(uid, admin, "all", &db.py().None().into_bound(db.py()))?;
    knowledge_catalog(db, &db.run(&sql, args)?, false)
}

#[pyfunction]
pub(super) fn knowledge_available<'py>(
    db: &Obj<'py>,
    uid: i64,
    admin: bool,
    chat: &Obj<'py>,
) -> PyResult<bool> {
    let (sql, args) =
        knowledge_bases_query(uid, admin, "any", &db.py().None().into_bound(db.py()))?;
    Ok(!db.one(&sql, args)?.is_none() || !knowledge_attachment_index(db, chat)?.is_empty())
}

#[pyfunction]
pub(super) fn knowledge_document_views<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let (sql, args) = knowledge_document_query(id, false)?;
    knowledge_documents(&db.run(&sql, args)?)
}

fn source_for<'py>(source: &Obj<'py>, internal: bool) -> PyResult<Obj<'py>> {
    source.call((), Some(&obj!(source.py(),"internal"=>internal)))
}

#[pyfunction]
pub(super) fn knowledge_vector_key<'py>(
    db: &Obj<'py>,
    query: &Obj<'py>,
    queries: VectorQueries<'py>,
    cache: &Dict<'py>,
    internal: bool,
    source: &Obj<'py>,
) -> PyResult<Option<(&'static str, Obj<'py>, bool)>> {
    if source_for(source, internal)?.is_none()
        || cache
            .get_item("down")?
            .map(|v| v.is_truthy())
            .transpose()?
            .unwrap_or(false)
    {
        return Ok(None);
    }
    let (check, _, args) = queries;
    if db.one(&check, args)?.is_none() {
        return Ok(None);
    }
    Ok(Some(("vector", query.clone(), internal)))
}

#[pyfunction]
pub(super) fn knowledge_vector_matches<'py>(
    db: &Obj<'py>,
    vector: &[u8],
    queries: VectorQueries<'py>,
    maximum: usize,
) -> PyResult<Vec<i64>> {
    // Consume this cursor on the same thread that owns the read-only connection.
    let (_, select, args) = queries;
    nearest(db.py(), vector, &db.run(&select, args)?, maximum)
}

#[pyfunction]
pub(super) fn knowledge_rank_candidates<'py>(
    db: &Obj<'py>,
    words: Vec<i64>,
    similar: Vec<i64>,
    limits: (u32, usize),
    cache: &Dict<'py>,
    options: (bool, bool),
    source: &Obj<'py>,
) -> PyResult<Ranked<'py>> {
    let Some(rows) = knowledge_load_ranked(db, words, similar, limits.0, limits.1)? else {
        return Ok(None);
    };
    let ranked = PyList::new(db.py(), rows)?;
    let (vectors, internal) = options;
    let src = if vectors {
        source_for(source, internal)?
    } else {
        db.py().None().into_bound(db.py())
    };
    let texts = knowledge_rerank(&ranked, &src, cache)?;
    Ok(Some((ranked, texts)))
}

#[pyfunction]
pub(super) fn knowledge_record_page<'py>(
    db: &Obj<'py>,
    uid: i64,
    bases: &Obj<'py>,
    body: &Obj<'py>,
    today: &str,
    layout: (usize, usize),
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let done = PySet::empty(py)?;
    let mode = body.getattr("mode")?;
    let shared = body.getattr("shared")?.is_truthy()?;
    if let Some((sql, args)) = deadline_lookup(py, uid, mode.extract()?, shared)? {
        for row in db.run(&sql, args)?.try_iter()? {
            let row = row?;
            done.add((row.get_item(0)?, row.get_item(1)?))?;
        }
    }
    record_page_by(
        bases,
        body,
        today,
        &done,
        |id, state| {
            let doc = PyString::new(py, id);
            Ok(
                knowledge_indexed_text(db, &doc, &state, layout.0, layout.1)?
                    .unwrap_or_else(|| py.None().into_bound(py)),
            )
        },
        maximum,
    )
}

#[pyfunction]
pub(super) fn knowledge_mark_deadline<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &str,
    kb: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let shared = body.getattr("shared")?.is_truthy()?;
    if shared && knowledge_is_shared(db, kb)?.is_none() {
        return Ok(None);
    }
    let done = body.getattr("done")?.is_truthy()?;
    let key = body.getattr("key")?;
    let (sql, args) = deadline_query(db.py(), uid, id, key.extract()?, shared, done)?;
    db.run(&sql, args)?;
    Ok(Some(obj!(db.py(),"done"=>done)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_worker_next, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_queue_missing, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_visible_ids, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_owner_bases, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_available, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_document_views, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_vector_key, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_vector_matches, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_rank_candidates, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_record_page, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_mark_deadline, m)?)?;
    Ok(())
}
