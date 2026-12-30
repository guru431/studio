//! Scanning state transitions and page selections on the active database.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn scan_job_detail<'py>(
    db: &Obj<'py>,
    stage: &Obj<'py>,
    scan_id: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE scans SET detail = ? WHERE id = ? AND state = 'working'",
        (stage, scan_id),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn scan_update_name<'py>(
    db: &Obj<'py>,
    name: &Obj<'py>,
    scan_id: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE scans SET name = ? WHERE id = ?", (name, scan_id))?;
    Ok(())
}

#[pyfunction]
pub(super) fn scan_move_to_trash<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    scan_id: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE scans SET deleted = ?, trashed_with_translation = 0 WHERE id = \
        ?",
        (now, scan_id),
    )?;
    Ok(())
}

#[pyfunction]
fn scan_remove_record<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<()> {
    db.run("DELETE FROM scans WHERE id = ?", (scan_id,))?;
    Ok(())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn scan_chat_attachment<'py>(
    db: &Obj<'py>,
    attachment: &Obj<'py>,
    uid: &Obj<'py>,
    name: &Obj<'py>,
    media_id: &Obj<'py>,
    text: &Obj<'py>,
    chars: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    db.run("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created) \
        VALUES (?, ?, NULL, 'document', ?, ?, ?, ?, ?)", (attachment, uid, name, media_id, text, chars, now))?;
    Ok(())
}

#[pyfunction]
pub(super) fn scan_attach_page<'py>(
    db: &Obj<'py>,
    media_id: &Obj<'py>,
    scan_id: &Obj<'py>,
    page: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE scan_pages SET media_id = ? WHERE scan_id = ? AND n = ?",
        (media_id, scan_id, page),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn scan_save_coordinates<'py>(
    db: &Obj<'py>,
    boxes: &Obj<'py>,
    scan_id: &Obj<'py>,
    page: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE scan_pages SET boxes = ? WHERE scan_id = ? AND n = ?",
        (boxes, scan_id, page),
    )?;
    Ok(())
}

#[pyfunction]
fn scan_page_records<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT n, state, text, detail, media_id, recognized IS NOT NULL AS edited FROM scan_pages \
        WHERE scan_id = ? ORDER BY n",
        (scan_id,),
    )
}

#[pyfunction]
pub(super) fn scan_recognized_pages<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all("SELECT n, text, detail, recognized FROM scan_pages WHERE scan_id = ? AND state IN ('done', \
        'layer') AND text IS NOT NULL", (scan_id,))
}

#[pyfunction]
pub(super) fn scan_waiting_pages<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all(
        "SELECT n, media_id FROM scan_pages WHERE scan_id = ? AND state = 'waiting' ORDER BY \
        n",
        (scan_id,),
    )
}

#[pyfunction]
pub(super) fn scan_job_record<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT * FROM scans WHERE id = ?", (scan_id,))
}

#[pyfunction]
pub(super) fn scan_cancel_state<'py>(
    db: &Obj<'py>,
    scan_id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT state FROM scans WHERE id = ? AND user_id = ? AND deleted IS \
        NULL",
        (scan_id, uid),
    )
}

#[pyfunction]
pub(super) fn scan_purge_record<'py>(
    db: &Obj<'py>,
    scan_id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id, source_media_id FROM scans WHERE id = ? AND user_id = ?",
        (scan_id, uid),
    )
}

#[pyfunction]
pub(super) fn scan_layer_pages<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all("SELECT n, state, text, recognized, boxes, media_id FROM scan_pages WHERE scan_id = ? ORDER \
        BY n", (scan_id,))
}

#[pyfunction]
pub(super) fn scan_first_page<'py>(db: &Obj<'py>, scan_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT min(n) FROM scan_pages WHERE scan_id = ?",
        (scan_id,),
    )?
    .get_item(0)
}

#[pyfunction]
pub(super) fn scan_fail_publication<'py>(
    db: &Obj<'py>,
    detail: &Obj<'py>,
    now: &Obj<'py>,
    scan_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "UPDATE scans SET state='error', detail=?, finished=? WHERE id=? AND finished IS NULL \
        RETURNING attachment_id",
        (detail, now, scan_id),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_job_detail, m)?)?;
    m.add_function(wrap_pyfunction!(scan_update_name, m)?)?;
    m.add_function(wrap_pyfunction!(scan_move_to_trash, m)?)?;
    m.add_function(wrap_pyfunction!(scan_remove_record, m)?)?;
    m.add_function(wrap_pyfunction!(scan_chat_attachment, m)?)?;
    m.add_function(wrap_pyfunction!(scan_attach_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_save_coordinates, m)?)?;
    m.add_function(wrap_pyfunction!(scan_page_records, m)?)?;
    m.add_function(wrap_pyfunction!(scan_recognized_pages, m)?)?;
    m.add_function(wrap_pyfunction!(scan_waiting_pages, m)?)?;
    m.add_function(wrap_pyfunction!(scan_job_record, m)?)?;
    m.add_function(wrap_pyfunction!(scan_cancel_state, m)?)?;
    m.add_function(wrap_pyfunction!(scan_purge_record, m)?)?;
    m.add_function(wrap_pyfunction!(scan_layer_pages, m)?)?;
    m.add_function(wrap_pyfunction!(scan_first_page, m)?)?;
    m.add_function(wrap_pyfunction!(scan_fail_publication, m)?)?;
    Ok(())
}
