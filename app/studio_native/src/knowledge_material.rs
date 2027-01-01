//! Защищённые поля, оригиналы и фрагменты базы знаний.
use crate::agent_json::{default_json, json_decode};
use crate::binary::{base64_data, base64_text};
use crate::evidence::join_chunks;
use crate::knowledge_queries::{knowledge_full, knowledge_reveal};
use crate::knowledge_store::{knowledge_citations, knowledge_load_scope};
use crate::knowledge_view::{knowledge_mask, knowledge_subset};
use crate::lookup::record_key;
use crate::project_content::content_selection;
use crate::records::record_dates;
use crate::retrieval::knowledge_result_by;
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn knowledge_prepare<'py>(
    name: &str,
    data: &Obj<'py>,
    text: &str,
    encrypt: &Obj<'py>,
) -> PyResult<(String, Obj<'py>, Option<Obj<'py>>)> {
    let py = data.py();
    let (masked, secrets) = knowledge_mask(py, text, name.to_ascii_lowercase().ends_with(".xlsx"))?;
    let original = encrypt.call1((base64_text(data)?,))?;
    let hidden = if secrets.is_empty() {
        None
    } else {
        Some(encrypt.call1((default_json(&secrets.into_bound_py_any(py)?)?,))?)
    };
    Ok((masked, original, hidden))
}

#[pyfunction]
pub(super) fn knowledge_visible_document<'py>(
    db: &Obj<'py>,
    uid: i64,
    doc: &Obj<'py>,
    visible: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row=db.one("SELECT id, kb_id, name FROM kb_documents WHERE id=? AND deleted IS NULL AND kb_id IS NOT NULL", (doc,))?;
    if row.is_none() {
        return Ok(None);
    }
    let bases = PyList::new(db.py(), [row.get_item("kb_id")?])?;
    if visible.call1((uid, bases))?.is_truthy()? {
        Ok(Some(row))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn knowledge_read_text<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    overlap: isize,
) -> PyResult<Obj<'py>> {
    let rows = db.run(
        "SELECT n,text FROM kb_chunks WHERE doc_id=? ORDER BY n",
        (doc,),
    )?;
    join_chunks(&rows, overlap)
}

#[pyfunction]
pub(super) fn knowledge_deadline_present<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    key: &str,
    overlap: isize,
) -> PyResult<bool> {
    let py = db.py();
    let text = knowledge_read_text(db, &doc.get_item("id")?, overlap)?;
    let name = doc.get_item("name")?;
    // Проверяем только ключи строк со сроками, без создания карточек и разбора участников.
    let dates = record_dates(py, name.extract()?, text.extract()?, "", true, "", "");
    Ok(py.detach(|| {
        dates
            .into_iter()
            .any(|(i, _, line)| record_key(i, line) == key)
    }))
}

#[pyfunction]
pub(super) fn knowledge_read_full<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    name: &Obj<'py>,
    overlap: isize,
) -> PyResult<Dict<'py>> {
    let row = db.one(
        "SELECT secrets IS NULL FROM kb_originals WHERE doc_id=?",
        (doc,),
    )?;
    knowledge_full(name, &knowledge_read_text(db, doc, overlap)?, &row)
}

#[pyfunction]
fn knowledge_decode_file<'py>(row: &Obj<'py>, decrypt: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    base64_data(&decrypt.call1((row.get_item(0)?,))?)
}

#[pyfunction]
pub(crate) fn knowledge_secret<'py>(
    row: &Obj<'py>,
    number: &Obj<'py>,
    decrypt: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if !row.is_truthy()? || !row.get_item(0)?.is_truthy()? || !number.gt(0)? {
        return Ok(None);
    }
    let raw = decrypt.call1((row.get_item(0)?,))?;
    knowledge_reveal(&json_decode(&raw)?, number)
}

#[pyfunction]
fn knowledge_exact_part<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    part: &Obj<'py>,
    subset: &Obj<'py>,
    hit: &Obj<'py>,
) -> PyResult<List<'py>> {
    let row = db.one(
        "SELECT text FROM kb_chunks WHERE doc_id=? AND n=?",
        (doc, part),
    )?;
    let result = PyList::empty(db.py());
    if !row.is_none() {
        result.append(hit.call1((subset.get_item(doc)?, part, row.get_item(0)?, 1, doc))?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(crate) fn knowledge_original<'py>(db: &Obj<'py>, doc: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT original FROM kb_originals WHERE doc_id=? AND secrets IS NULL",
        (doc,),
    )
}

#[pyfunction]
pub(crate) fn knowledge_masked_fields<'py>(db: &Obj<'py>, doc: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT secrets FROM kb_originals WHERE doc_id=?", (doc,))
}

#[pyfunction]
fn knowledge_page_marker<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    part: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT text FROM kb_chunks WHERE doc_id=? AND n<=? AND instr(text,'[стр. ') ORDER BY n DESC \
        LIMIT 1",
        (doc, part),
    )
}

// Для запроса по точному номеру фрагмента не обращаемся к модели.
// После асинхронного поиска область сверяем повторно, до чтения ссылок и страниц.
#[pyclass(module = "studio_native._core")]
pub(crate) struct KnowledgeFilter {
    uid: i64,
    scope: Py<PyDict>,
    dates: Py<PyDict>,
    recent: Option<usize>,
    #[pyo3(get)]
    pub(crate) query: String,
    #[pyo3(get)]
    pub(crate) subset: Py<PyDict>,
    #[pyo3(get)]
    pub(crate) limit: usize,
    #[pyo3(get)]
    pub(crate) exact: Option<Py<PyList>>,
}

fn documents<'py>(
    db: &Obj<'py>,
    uid: i64,
    scope: &Dict<'py>,
    app: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let empty = PyTuple::empty(db.py());
    let bases = scope.call_method1("get", ("kb_ids", &empty))?;
    let files = scope.call_method1("get", ("attachment_ids", &empty))?;
    knowledge_load_scope(db, uid, &bases, &files, &app.getattr("visible_ids")?)
}

#[pymethods]
impl KnowledgeFilter {
    #[new]
    pub(crate) fn new<'py>(
        db: &Obj<'py>,
        uid: i64,
        scope: &Dict<'py>,
        query: &Obj<'py>,
        options: &Obj<'py>,
        uploaded: &Obj<'py>,
        app: &Obj<'py>,
    ) -> PyResult<Self> {
        let docs = documents(db, uid, scope, app)?;
        let (dates, subset, limit, recent) = content_selection(
            db,
            &docs,
            options,
            uploaded,
            app.getattr("CANDIDATES")?.extract()?,
        )?;
        let query = query.call_method0("strip")?.extract()?;
        let id = options.getattr("document_id")?;
        let exact = if id.is_truthy()? {
            Some(
                knowledge_exact_part(
                    db,
                    &id,
                    &options.getattr("part")?,
                    &subset,
                    &app.getattr("Hit")?,
                )?
                .unbind(),
            )
        } else {
            None
        };
        Ok(Self {
            uid,
            scope: scope.clone().unbind(),
            dates: dates.unbind(),
            recent,
            query,
            subset: subset.unbind(),
            limit,
            exact,
        })
    }

    pub(crate) fn finish<'py>(
        &self,
        db: &Obj<'py>,
        hits: &Obj<'py>,
        app: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let current = documents(db, self.uid, self.scope.bind(py), app)?;
        let dates = self.dates.bind(py);
        let hits = PyList::new(py, knowledge_subset(hits, dates, self.recent, &current)?)?;
        let view = PyList::new(
            py,
            knowledge_citations(db, &hits, &app.getattr("_chunk_hash")?)?,
        )?;
        knowledge_result_by(
            &self.query,
            &hits,
            &view,
            dates,
            |id, n| knowledge_page_marker(db, &PyString::new(py, id), &n.into_bound_py_any(py)?),
            app.getattr("NOTHING")?.extract()?,
        )
    }
}

#[pyfunction]
pub(crate) fn knowledge_is_shared<'py>(db: &Obj<'py>, kb: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM knowledge_bases WHERE id=? AND user_id IS NULL",
        (kb,),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<KnowledgeFilter>()?;
    m.add_function(wrap_pyfunction!(knowledge_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_visible_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_read_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_deadline_present, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_read_full, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_decode_file, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_secret, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_exact_part, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_original, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_masked_fields, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_page_marker, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_is_shared, m)?)?;
    Ok(())
}
