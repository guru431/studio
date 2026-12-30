//! Media ownership, gateway reservations and removal.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn photo_move_to_trash<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    image: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE images SET deleted = ? WHERE id = ?", (now, image))?;
    Ok(())
}

#[pyfunction]
fn media_owned_record<'py>(db: &Obj<'py>, media: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM media WHERE id = ? AND user_id = ?",
        (media, uid),
    )
}

#[pyfunction]
pub(super) fn video_move_to_trash<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    video: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE videos SET deleted = ? WHERE id = ?", (now, video))?;
    Ok(())
}

#[pyfunction]
pub(super) fn video_drop_unbound<'py>(db: &Obj<'py>, video: &Obj<'py>) -> PyResult<()> {
    db.run(
        "DELETE FROM videos WHERE id = ? AND gateway_id IS NULL",
        (video,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn video_has_reservation<'py>(db: &Obj<'py>, gateway: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT 1 FROM videos WHERE gateway_id = ?", (gateway,))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_move_to_trash, m)?)?;
    m.add_function(wrap_pyfunction!(media_owned_record, m)?)?;
    m.add_function(wrap_pyfunction!(video_move_to_trash, m)?)?;
    m.add_function(wrap_pyfunction!(video_drop_unbound, m)?)?;
    m.add_function(wrap_pyfunction!(video_has_reservation, m)?)?;
    Ok(())
}
