//! Индексация и поиск. Между пачками модель может измениться, а документ исчезнуть.
use crate::knowledge_index::knowledge_index_state;
use crate::knowledge_search::knowledge_rank_candidates;
use crate::knowledge_store::{
    knowledge_check_index, knowledge_commit_batch, knowledge_next_batch, knowledge_search_words,
};
use crate::knowledge_view::knowledge_hits;
use crate::sqlite::Obj;
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString, PyTuple};

#[path = "knowledge_jobs.rs"]
mod jobs;

#[pyclass(module = "studio_native._core")]
struct IndexBatches {
    doc: Py<PyAny>,
    pending: Option<(Py<PyAny>, Py<PyList>)>,
    finished: bool,
}

impl IndexBatches {
    fn stop<'py>(&mut self, db: &Obj<'py>, status: &str) -> PyResult<()> {
        self.finished = true;
        self.pending = None;
        knowledge_index_state(
            db,
            PyString::new(db.py(), status).as_any(),
            self.doc.bind(db.py()),
        )
    }
}

#[pymethods]
impl IndexBatches {
    #[new]
    fn new(db: &Obj<'_>, doc: &Obj<'_>, size: usize, overlap: usize) -> PyResult<Self> {
        let mut job = Self {
            doc: doc.clone().unbind(),
            pending: None,
            finished: false,
        };
        if !knowledge_check_index(db, doc, size, overlap)? {
            job.stop(db, "error")?;
        }
        Ok(job)
    }

    fn advance<'py>(
        &mut self,
        db: &Obj<'py>,
        vectors: Option<&Bound<'py, PyList>>,
        active: &str,
        limit: usize,
        source: &Obj<'py>,
        private: &Obj<'py>,
    ) -> PyResult<Option<(Obj<'py>, bool)>> {
        if self.finished {
            return Ok(None);
        }
        let py = db.py();
        if let Some((found, rows)) = self.pending.take() {
            let vectors =
                vectors.ok_or_else(|| pyo3::exceptions::PyValueError::new_err("vectors"))?;
            // При смене источника прежние векторы отбрасываются, выборка выполняется заново.
            if !knowledge_commit_batch(db, found.bind(py), rows.bind(py), vectors, source)? {
                self.stop(db, "ready")?;
                return Ok(None);
            }
        }
        let doc = self.doc.bind(py);
        let Some(batch) = knowledge_next_batch(db, doc, active, limit, source)? else {
            self.finished = true;
            return Ok(None);
        };
        if batch.is(PyBool::new(py, false)) {
            self.stop(db, "ready")?;
            return Ok(None);
        }
        let internal = private.call1((doc,))?.is_truthy()?;
        self.pending = Some((
            batch.get_item(0)?.unbind(),
            batch.get_item(1)?.cast_into()?.unbind(),
        ));
        Ok(Some((batch.get_item(2)?, internal)))
    }

    fn failed(&mut self, db: &Obj<'_>, code: &Obj<'_>) -> PyResult<bool> {
        let unavailable = code.eq("none")?;
        self.stop(db, if unavailable { "ready" } else { "error" })?;
        Ok(!unavailable)
    }
}

#[pyclass(module = "studio_native._core")]
struct KnowledgeSearch {
    words: Vec<i64>,
    #[pyo3(get)]
    queries: Option<Py<PyTuple>>,
    found: Option<Py<PyList>>,
    docs: Py<PyAny>,
    maximum: usize,
    vectors: bool,
    internal: bool,
}

#[pymethods]
impl KnowledgeSearch {
    #[new]
    fn new<'py>(
        db: &Obj<'py>,
        query: &Obj<'py>,
        docs: &Obj<'py>,
        pattern: &Obj<'py>,
        maximum: usize,
        vectors: bool,
        internal: bool,
    ) -> PyResult<Self> {
        let (words, queries) = if docs.is_truthy()? && !trim(query.extract()?).is_empty() {
            let value = pattern.call1((query,))?;
            let (words, queries) = knowledge_search_words(db, value.extract()?, docs, maximum)?;
            (
                words,
                if vectors {
                    Some(queries.into_pyobject(db.py())?.unbind())
                } else {
                    None
                },
            )
        } else {
            (Vec::new(), None)
        };
        Ok(Self {
            words,
            queries,
            found: None,
            docs: docs.clone().unbind(),
            maximum,
            vectors,
            internal,
        })
    }

    fn rank<'py>(
        &mut self,
        db: &Obj<'py>,
        similar: Vec<i64>,
        rrf: u32,
        cache: &Bound<'py, PyDict>,
        source: &Obj<'py>,
    ) -> PyResult<Option<Bound<'py, PyList>>> {
        self.queries = None;
        if self.words.is_empty() && similar.is_empty() {
            return Ok(None);
        }
        let result = knowledge_rank_candidates(
            db,
            std::mem::take(&mut self.words),
            similar,
            (rrf, self.maximum),
            cache,
            (self.vectors, self.internal),
            source,
        )?;
        let Some((found, texts)) = result else {
            return Ok(None);
        };
        self.found = Some(found.unbind());
        Ok(texts)
    }

    fn hits<'py>(
        &mut self,
        scores: &Obj<'py>,
        limit: &Obj<'py>,
        hit: &Obj<'py>,
    ) -> PyResult<Vec<Obj<'py>>> {
        let py = scores.py();
        let Some(found) = self.found.take() else {
            return Ok(Vec::new());
        };
        knowledge_hits(
            found.bind(py).extract()?,
            scores,
            self.docs.bind(py),
            limit,
            hit,
        )
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    jobs::register(m)?;
    m.add_class::<IndexBatches>()?;
    m.add_class::<KnowledgeSearch>()?;
    Ok(())
}
