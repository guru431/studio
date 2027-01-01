//! History ownership, linked sections, presets and export order.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn chain_source_image<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    media_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM images WHERE user_id = ? AND media_id = ?",
        (uid, media_id),
    )
}

#[pyfunction]
pub(super) fn chain_visible_server<'py>(db: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM mcp_servers WHERE id = ? AND protected = 0",
        (sid,),
    )
}

#[pyfunction]
fn board_active_chats<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all("SELECT m.id, m.chat_id, m.created, c.title FROM messages m JOIN chats c ON c.id = m.chat_id \
        WHERE c.user_id = ? AND c.deleted IS NULL AND m.status = 'streaming' AND m.via = 'server' \
        ORDER BY m.created DESC", (uid,))
}

#[pyfunction]
pub(super) fn provider_presets<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT * FROM presets WHERE user_id = ? AND section = ? ORDER BY created DESC, id \
        DESC",
        (uid, section),
    )
}

#[pyfunction]
pub(super) fn provider_remove_preset<'py>(
    db: &Obj<'py>,
    preset_id: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "DELETE FROM presets WHERE id = ? AND user_id = ? AND section = ?",
        (preset_id, uid, section),
    )?
    .getattr("rowcount")
}

#[pyfunction]
pub(super) fn linked_section_rows<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    connection: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT section FROM section_links WHERE user_id IS ? AND connection_id = \
        ?",
        (uid, connection),
    )
}

#[pyfunction]
pub(super) fn linked_model_options<'py>(
    db: &Obj<'py>,
    options: &Obj<'py>,
    connection: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE connections SET model_options = ? WHERE id = ?",
        (options, connection),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn linked_default<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT connection_id, model FROM section_defaults WHERE user_id = ? AND section = \
        ?",
        (uid, section),
    )
}

#[pyfunction]
pub(super) fn linked_models<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &Obj<'py>,
    connection: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT models FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = \
        ?",
        (uid, section, connection),
    )
}

#[pyfunction]
pub(super) fn archive_project_rows<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.all(
        "SELECT id,name,description,context,memory_on,inbox,user_id FROM chat_projects WHERE \
        user_id=? OR id IN (SELECT project_id FROM chat_project_files WHERE user_id=?) ORDER BY \
        inbox DESC, created, id",
        (uid, uid),
    )
}

#[pyfunction]
pub(super) fn archive_dialog_ids<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.run(
        "SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL ORDER BY created, \
        id",
        (uid,),
    )
}

#[pyfunction]
pub(super) fn archive_media_location<'py>(
    db: &Obj<'py>,
    media_id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT rel_path FROM media WHERE id = ? AND user_id = ?",
        (media_id, uid),
    )
}

#[pyfunction]
pub(super) fn recycle_daily_usage<'py>(db: &Obj<'py>, cutoff: &Obj<'py>) -> PyResult<()> {
    db.run("DELETE FROM chat_daily_usage WHERE created < ?", (cutoff,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn recycle_record_purge<'py>(
    db: &Obj<'py>,
    key: &Obj<'py>,
    value: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
        (key, value),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn recycle_dialog_project<'py>(
    db: &Obj<'py>,
    chat_id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT project_id FROM chats WHERE id = ? AND user_id = ?",
        (chat_id, uid),
    )?
    .get_item(0)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chain_source_image, m)?)?;
    m.add_function(wrap_pyfunction!(chain_visible_server, m)?)?;
    m.add_function(wrap_pyfunction!(board_active_chats, m)?)?;
    m.add_function(wrap_pyfunction!(provider_presets, m)?)?;
    m.add_function(wrap_pyfunction!(provider_remove_preset, m)?)?;
    m.add_function(wrap_pyfunction!(linked_section_rows, m)?)?;
    m.add_function(wrap_pyfunction!(linked_model_options, m)?)?;
    m.add_function(wrap_pyfunction!(linked_default, m)?)?;
    m.add_function(wrap_pyfunction!(linked_models, m)?)?;
    m.add_function(wrap_pyfunction!(archive_project_rows, m)?)?;
    m.add_function(wrap_pyfunction!(archive_dialog_ids, m)?)?;
    m.add_function(wrap_pyfunction!(archive_media_location, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_daily_usage, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_record_purge, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_dialog_project, m)?)?;
    Ok(())
}
