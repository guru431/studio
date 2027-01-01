//! Translation progress, source scans and ordered text for export.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn translation_job_detail<'py>(
    db: &Obj<'py>,
    stage: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE translations SET detail = ? WHERE id = ? AND state = 'working'",
        (stage, translation),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn translation_set_origin<'py>(
    db: &Obj<'py>,
    language: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE translations SET detected_lang = ? WHERE id = ?",
        (language, translation),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn translation_target_language<'py>(
    db: &Obj<'py>,
    language: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE translations SET result_lang = ? WHERE id = ?",
        (language, translation),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn translation_page_states<'py>(
    db: &Obj<'py>,
    scan_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.all(
        "SELECT state, detail FROM scan_pages WHERE scan_id = ? ORDER BY n",
        (scan_id,),
    )
}

#[pyfunction]
pub(super) fn translation_job_record<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one("SELECT * FROM translations WHERE id = ?", (translation,))
}

#[pyfunction]
pub(super) fn translation_waiting_parts<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.all("SELECT n, source, box FROM translation_parts WHERE translation_id = ? AND state = 'waiting' \
        ORDER BY n", (translation,))
}

#[pyfunction]
pub(super) fn translation_first_box<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT box FROM translation_parts WHERE translation_id=? AND n=1",
        (translation,),
    )
}

#[pyfunction]
pub(super) fn translation_export_parts<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT state, source, text FROM translation_parts WHERE translation_id = ? ORDER BY \
        n",
        (translation,),
    )
}

#[pyfunction]
pub(super) fn translation_scan_progress<'py>(
    db: &Obj<'py>,
    scan_id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT state, detail FROM scans WHERE id = ? AND user_id = ?",
        (scan_id, uid),
    )
}

#[pyfunction]
pub(super) fn translation_source_boxes<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run("SELECT source, box FROM translation_parts WHERE translation_id = ? AND box IS NOT NULL ORDER \
        BY n", (translation,))
}

#[pyfunction]
pub(super) fn translation_export_pairs<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.all(
        "SELECT source, text FROM translation_parts WHERE translation_id=? ORDER BY \
        n",
        (translation,),
    )
}

#[pyfunction]
pub(super) fn translation_repeat_source<'py>(
    db: &Obj<'py>,
    translation: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT source FROM translations WHERE id = ?",
        (translation,),
    )?
    .get_item(0)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(translation_job_detail, m)?)?;
    m.add_function(wrap_pyfunction!(translation_set_origin, m)?)?;
    m.add_function(wrap_pyfunction!(translation_target_language, m)?)?;
    m.add_function(wrap_pyfunction!(translation_page_states, m)?)?;
    m.add_function(wrap_pyfunction!(translation_job_record, m)?)?;
    m.add_function(wrap_pyfunction!(translation_waiting_parts, m)?)?;
    m.add_function(wrap_pyfunction!(translation_first_box, m)?)?;
    m.add_function(wrap_pyfunction!(translation_export_parts, m)?)?;
    m.add_function(wrap_pyfunction!(translation_scan_progress, m)?)?;
    m.add_function(wrap_pyfunction!(translation_source_boxes, m)?)?;
    m.add_function(wrap_pyfunction!(translation_export_pairs, m)?)?;
    m.add_function(wrap_pyfunction!(translation_repeat_source, m)?)?;
    Ok(())
}
