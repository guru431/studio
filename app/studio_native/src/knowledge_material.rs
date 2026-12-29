//! Защищённые поля, оригиналы и фрагменты базы знаний.
use crate::agent_json::{default_json, json_decode};
use crate::binary::{base64_data, base64_text};
use crate::evidence::join_chunks;
use crate::knowledge_queries::{knowledge_full, knowledge_reveal};
use crate::knowledge_view::knowledge_mask;
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
fn knowledge_prepare<'py>(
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
fn knowledge_visible_document<'py>(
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
fn knowledge_read_full<'py>(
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
fn knowledge_secret<'py>(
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
fn knowledge_original<'py>(db: &Obj<'py>, doc: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT original FROM kb_originals WHERE doc_id=? AND secrets IS NULL",
        (doc,),
    )
}

#[pyfunction]
fn knowledge_masked_fields<'py>(db: &Obj<'py>, doc: &Obj<'py>) -> PyResult<Obj<'py>> {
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

#[pyfunction]
pub(crate) fn knowledge_is_shared<'py>(db: &Obj<'py>, kb: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM knowledge_bases WHERE id=? AND user_id IS NULL",
        (kb,),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_visible_document, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_read_text, m)?)?;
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
