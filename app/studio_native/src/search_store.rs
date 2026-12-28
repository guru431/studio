//! FTS5 repairs use the same normalized text and triggers as ordinary writes.
use crate::history_search::search_nfc;
use crate::record_visibility::{index_document, search_index_writes};
use crate::sqlite::{Db, Obj, apply};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn search_rebuild(db: &Obj<'_>, titles: &Bound<'_, PyDict>, normalized: &str) -> PyResult<()> {
    apply(db, search_index_writes(titles, normalized)?)
}

#[pyfunction]
fn search_restore<'py>(
    db: &Obj<'py>,
    section: &str,
    item: &Obj<'py>,
    titles: &Bound<'py, PyDict>,
    docs: &Bound<'py, PyDict>,
) -> PyResult<()> {
    let ((delete, params), (live, key), writes) = index_document(section, item, titles, docs)?;
    db.run(&delete, params)?;
    if db.one(&live, key)?.is_truthy()? {
        apply(db, writes)?;
    }
    Ok(())
}

#[pyfunction]
fn search_compose(db: &Obj<'_>, flag: &str) -> PyResult<usize> {
    if !db
        .one("SELECT 1 FROM settings WHERE key = ?", (flag,))?
        .is_none()
    {
        return Ok(0);
    }
    let stale = search_nfc(&db.run(
        "SELECT id, section, item, part, user_id, model, created, body FROM search_docs",
        (),
    )?)?;
    for row in &stale {
        // Delete with the original body before the corresponding insert updates FTS.
        db.run("DELETE FROM search_docs WHERE id = ?", (row.get_item(0)?,))?;
        db.run(
            "INSERT INTO search_docs(id, section, item, part, user_id, model, created, body) \
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )?;
    }
    db.run("INSERT INTO settings(key, value) VALUES (?, '1')", (flag,))?;
    Ok(stale.len())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(search_rebuild, m)?)?;
    m.add_function(wrap_pyfunction!(search_restore, m)?)?;
    m.add_function(wrap_pyfunction!(search_compose, m)?)?;
    Ok(())
}
