//! Start queued documents, persist recognition progress and retrieve translation previews.
use crate::document_batches::{scan_coordinates_query, translation_previews_query};
use crate::document_queries::{scan_occupancy_query, translation_queue_query};
use crate::document_records::{
    document_begin, scan_attachment_update, scan_queue_query, scan_store_page,
};
use crate::sqlite::{Db, Obj};
use crate::translation_jobs::translation_previews;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn document_next_job<'py>(
    db: &Obj<'py>,
    uid: i64,
    lane: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if lane.is_none() {
        let (sql, args) = scan_queue_query(uid, false);
        db.one(sql, args)
    } else {
        let (sql, args) = translation_queue_query(uid, lane, false)?;
        db.one(&sql, args)
    }
}

#[pyfunction]
pub(super) fn document_start_job<'py>(
    db: &Obj<'py>,
    job: &Obj<'py>,
    translation: bool,
) -> PyResult<Option<Obj<'py>>> {
    let (sql, args) = document_begin(job, translation)?;
    if translation {
        return Ok(Some(db.one(sql, args)?));
    }
    db.run(sql, args)?;
    Ok(None)
}

#[pyfunction]
pub(super) fn scan_has_running(db: &Obj<'_>, running: &Obj<'_>) -> PyResult<bool> {
    let (sql, args) = scan_occupancy_query(None, running)?;
    Ok(!db.one(&sql, args)?.is_none())
}

#[pyfunction]
fn scan_write_attachment<'py>(
    db: &Obj<'py>,
    attachment: &Obj<'py>,
    text: &Obj<'py>,
) -> PyResult<()> {
    if let Some((sql, args)) = scan_attachment_update(attachment, text, false)? {
        db.run(sql, args)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_complete_page<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    n: i64,
    state: &str,
    text: &Obj<'py>,
    reason: &Obj<'py>,
    original: &Obj<'py>,
) -> PyResult<()> {
    let (page, progress) = scan_store_page(id, n, state, text, reason, original)?;
    for (sql, args) in [page, progress] {
        db.run(sql, args)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_line_pages<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    wanted: &str,
) -> PyResult<Obj<'py>> {
    let (sql, args) = scan_coordinates_query(id, wanted, false);
    db.all(&sql, args)
}

#[pyfunction]
fn translation_photo_heads<'py>(
    db: &Obj<'py>,
    ids: &Obj<'py>,
    max: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let Some((sql, args)) = translation_previews_query(ids)? else {
        return Ok(PyDict::new(db.py()));
    };
    translation_previews(&db.run(sql, args)?, max)
}

#[pyfunction]
pub(super) fn scan_apply_revisions<'py>(
    db: &Obj<'py>,
    job: &Obj<'py>,
    check: &Obj<'py>,
    updates: (&str, Obj<'py>),
) -> PyResult<()> {
    // The correction ran on a worker thread. A cancellation may have won the race.
    check.call1((job,))?;
    db.batch(updates.0, updates.1)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_apply_revisions, m)?)?;
    m.add_function(wrap_pyfunction!(document_next_job, m)?)?;
    m.add_function(wrap_pyfunction!(document_start_job, m)?)?;
    m.add_function(wrap_pyfunction!(scan_has_running, m)?)?;
    m.add_function(wrap_pyfunction!(scan_write_attachment, m)?)?;
    m.add_function(wrap_pyfunction!(scan_complete_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_line_pages, m)?)?;
    m.add_function(wrap_pyfunction!(translation_photo_heads, m)?)?;
    Ok(())
}
