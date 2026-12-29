//! Источник эмбеддингов, чтение текстов и приём документов базы знаний.
use crate::knowledge::pack;
use crate::knowledge_context::knowledge_source_ready;
use crate::knowledge_material::knowledge_read_text;
use crate::knowledge_store::knowledge_check_index;
use crate::knowledge_view::knowledge_pdf;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};

#[pyfunction]
fn knowledge_active_source<'py>(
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

#[pyfunction]
fn knowledge_indexed_text<'py>(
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
fn knowledge_search_scope<'py>(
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
    m.add_function(wrap_pyfunction!(knowledge_active_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_unit_vector, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_ingest_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_indexed_text, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_search_scope, m)?)?;

    Ok(())
}
