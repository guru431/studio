//! Источник эмбеддингов, чтение текстов и приём документов базы знаний.
use crate::bounded_body::BoundedBody;
use crate::knowledge::pack;
use crate::knowledge_context::knowledge_source_ready;
use crate::knowledge_material::{knowledge_prepare, knowledge_read_text};
use crate::knowledge_store::knowledge_check_index;
use crate::knowledge_view::knowledge_pdf;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyTuple};

#[pyclass(module = "studio_native._core")]
pub(crate) struct KnowledgeUpload {
    body: BoundedBody,
    maximum: usize,
    exception: Py<PyAny>,
}

impl KnowledgeUpload {
    fn refused(&self, py: Python<'_>) -> PyResult<PyErr> {
        let words = format!(
            "файл должен быть непустым и не больше {} МиБ",
            self.maximum >> 20
        );
        let detail = obj!(py, "code" => "document", "message" => words);
        Ok(PyErr::from_value(
            self.exception.bind(py).call1((413, detail))?,
        ))
    }
}

#[pymethods]
impl KnowledgeUpload {
    #[new]
    pub(crate) fn new(headers: &Obj<'_>, maximum: usize, exception: &Obj<'_>) -> PyResult<Self> {
        let py = headers.py();
        let upload = Self {
            body: BoundedBody::new(maximum),
            maximum,
            exception: exception.clone().unbind(),
        };
        let length = headers
            .call_method1("get", ("content-length", ""))?
            .call_method0("strip")?;
        if length.call_method0("isdigit")?.is_truthy()?
            && py.get_type::<PyInt>().call1((length,))?.gt(maximum)?
        {
            return Err(upload.refused(py)?);
        }
        Ok(upload)
    }

    pub(crate) fn append(&mut self, data: &Obj<'_>) -> PyResult<()> {
        if !self.body.append(data)? {
            return Err(self.refused(data.py())?);
        }
        Ok(())
    }

    pub(crate) fn finish<'py>(
        &mut self,
        request: &Obj<'py>,
        recheck: &Obj<'py>,
        unquote: &Obj<'py>,
        clean: &Obj<'py>,
    ) -> PyResult<(Obj<'py>, Bound<'py, PyBytes>)> {
        let raw = self.body.take(request.py())?;
        if raw.as_bytes().is_empty() {
            return Err(self.refused(request.py())?);
        }
        recheck.call1((request,))?;
        let encoded = request
            .getattr("headers")?
            .call_method1("get", ("x-studio-name", ""))?;
        let name = clean.call1((unquote.call1((encoded,))?,))?;
        Ok((name, raw))
    }
}

#[pyfunction]
pub(super) fn knowledge_active_source<'py>(
    src: &Obj<'py>,
    internal: &Obj<'py>,
    shared: &Obj<'py>,
    blocked: &Obj<'py>,
    trusted: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    if src.is_none() {
        return Ok(None);
    }
    let conn = shared.call1((src.get_item("connection_id")?,))?;
    Ok(knowledge_source_ready(&conn, internal, blocked, trusted)?.then_some((src.clone(), conn)))
}

#[pyfunction]
pub(super) fn knowledge_unit_vector<'py>(
    values: &Bound<'py, PyList>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = values.py();
    // Сохраняем округление hypot до упаковки float32, включая крайние масштабы.
    let norm = py
        .import("math")?
        .call_method1("hypot", PyTuple::new(py, values)?)?
        .extract::<f64>()?;
    pack(py, values, if norm == 0.0 { 1.0 } else { norm })
}

#[pyfunction]
fn knowledge_ingest_text<'py>(
    name: &str,
    data: &Obj<'py>,
    documents: &Obj<'py>,
    worker: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = data.py();
    if !name.to_ascii_lowercase().ends_with(".pdf") {
        return documents.call_method1("extract", (name, data));
    }
    let pages = if worker.call_method0("enabled")?.is_truthy()? {
        worker.call_method1("run", ("kb_pdf", PyList::new(py, [(name, data)])?))?
    } else {
        documents.call_method1("pdf_page_texts", (data,))?
    };
    let text = knowledge_pdf(&pages)?;
    if text.is_empty() {
        return Err(PyErr::from_value(
            documents.call_method1("DocumentError", (documents.getattr("SCAN")?,))?,
        ));
    }
    text.into_bound_py_any(py)
}

// Всё до повторной проверки сессии выполняется одной работой в пуле потоков.
#[pyfunction]
fn knowledge_ingest_document<'py>(
    name: &str,
    data: &Obj<'py>,
    documents: &Obj<'py>,
    worker: &Obj<'py>,
    encrypt: &Obj<'py>,
    empty: &Obj<'py>,
) -> PyResult<(String, Obj<'py>, Option<Obj<'py>>)> {
    let text = knowledge_ingest_text(name, data, documents, worker)?;
    let text = text.extract::<&str>()?;
    if crate::text::trim(text).is_empty() {
        return Err(PyErr::from_value(
            documents.call_method1("DocumentError", (empty,))?,
        ));
    }
    knowledge_prepare(name, data, text, encrypt)
}

#[pyfunction]
pub(super) fn knowledge_indexed_text<'py>(
    db: &Obj<'py>,
    doc: &Obj<'py>,
    state: &Obj<'py>,
    size: usize,
    overlap: usize,
) -> PyResult<Option<Obj<'py>>> {
    if state.eq("ready")? || state.eq("done")? || knowledge_check_index(db, doc, size, overlap)? {
        return Ok(Some(knowledge_read_text(db, doc, overlap as isize)?));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn knowledge_search_scope<'py>(
    task: &Obj<'py>,
    ids: &Obj<'py>,
    knowledge: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<(Bound<'py, PyDict>, bool)> {
    let py = task.py();
    let uid = task.getattr("user_id")?;
    let chat = task.getattr("chat_id")?;
    let scope = PyDict::new(py);
    if ids.is_truthy()? {
        scope.set_item("kb_ids", ids)?;
    } else {
        let mut chosen = knowledge.call_method1("chat_kbs", (&uid, &chat))?;
        if !chosen.is_truthy()? {
            let bases = PyList::empty(py);
            for row in knowledge.call_method1("bases", (&uid,))?.try_iter()? {
                bases.append(row?.get_item("id")?)?;
            }
            chosen = bases.into_any();
        }
        let attachments = PyList::empty(py);
        for id in knowledge
            .call_method1("big_attachments", (&chat,))?
            .try_iter()?
        {
            attachments.append(id?)?;
        }
        scope.set_item("kb_ids", chosen)?;
        scope.set_item("attachment_ids", attachments)?;
    }
    let internal = protected.call1((uid, chat))?.is_truthy()? || {
        let conn = task.getattr("conn")?;
        conn.is_truthy()? && conn.getattr("routed")?.is_truthy()?
    };
    Ok((scope, internal))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<KnowledgeUpload>()?;
    m.add_function(wrap_pyfunction!(knowledge_ingest_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_active_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_unit_vector, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_ingest_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_indexed_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_search_scope, m)?)?;

    Ok(())
}
