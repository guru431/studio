//! Сохранение медиа диалога, очереди заданий и истории результатов MCP.
use crate::agent_json::default_json;
use crate::mcp_session::mcp_chat_media;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
pub(super) fn mcp_dialog_media<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let rows = db.run(
        "SELECT id, name, mime, size, created FROM chat_media WHERE chat_id = ? \
        AND deleted IS NULL ORDER BY created, rowid",
        (chat,),
    )?;
    mcp_chat_media(&rows)
}

#[pyfunction]
pub(super) fn mcp_media_size<'py>(db: &Obj<'py>, media: &Obj<'py>) -> PyResult<i64> {
    db.one("SELECT size FROM media WHERE id = ?", (media,))?
        .get_item(0)?
        .extract()
}

#[pyfunction]
pub(crate) fn mcp_add_media<'py>(
    db: &Obj<'py>,
    uid: i64,
    request: &Obj<'py>,
    chat: &Obj<'py>,
    file: (Obj<'py>, Obj<'py>, Obj<'py>),
    checks: (Obj<'py>, Obj<'py>, Obj<'py>),
    providers: (Obj<'py>, Obj<'py>),
) -> PyResult<Bound<'py, PyDict>> {
    let (recheck, check, current) = checks;
    let (uuid, clock) = providers;
    // Загрузка могла пережить закрытие сессии, удаление истории или самого диалога.
    recheck.call1((request,))?;
    check.call1((uid,))?;
    current.call1((uid, chat))?;
    let (name, mime, media) = file;
    let size = mcp_media_size(db, &media)?;
    let id = uuid.call0()?.getattr("hex")?;
    let now = clock.call0()?;
    db.run(
        "INSERT INTO chat_media(id, chat_id, user_id, name, mime, size, media_id, created) \
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (&id, chat, uid, &name, &mime, size, media, &now),
    )?;
    Ok(obj!(db.py(),"id"=>id,"name"=>name,"mime"=>mime,"size"=>size,"created"=>now))
}

#[pyfunction]
pub(super) fn mcp_trash_media<'py>(
    db: &Obj<'py>,
    uid: i64,
    chat: &Obj<'py>,
    id: &Obj<'py>,
    busy: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<bool> {
    let item = db.one(
        "SELECT 1 FROM chat_media WHERE id = ? AND chat_id = ? AND user_id = ? AND deleted IS NULL",
        (id, chat, uid),
    )?;
    if item.is_none() {
        return Ok(false);
    }
    busy.call1((chat,))?;
    db.run(
        "UPDATE chat_media SET deleted = ? WHERE id = ?",
        (clock.call0()?, id),
    )?;
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_remove_media<'py>(db: &Obj<'py>, uid: i64, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "DELETE FROM chat_media WHERE id = ? AND user_id = ? RETURNING chat_id, media_id",
        (id, uid),
    )
}

#[pyfunction]
pub(super) fn mcp_end_history<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    status: &Obj<'py>,
    error: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<bool> {
    let row=db.one("UPDATE mcp_section_jobs SET status = ?, error = ?, remote_id = NULL, finished = ?, \
        result = CASE WHEN section = 'speech' THEN json_remove(result, '$.speech_batch') ELSE result END \
        WHERE id = ? RETURNING section",(status,error,now,rid))?;
    Ok(!row.is_none() && row.get_item("section")?.eq("transcribe")?)
}

#[pyfunction]
pub(crate) fn mcp_retry_budget<'py>(
    db: &Obj<'py>,
    uid: i64,
    media: &Obj<'py>,
    maximum: i64,
) -> PyResult<i64> {
    let row = db.one(
        "SELECT coalesce(sum(size), 0) FROM media WHERE user_id = ? AND id IN \
        (SELECT value FROM json_each(?))",
        (uid, default_json(media)?),
    )?;
    Ok(maximum - row.get_item(0)?.extract::<i64>()?)
}

#[pyfunction]
pub(super) fn mcp_trash_gallery<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    section: &Obj<'py>,
    source: &Obj<'py>,
    active: &Obj<'py>,
    clock: &Obj<'py>,
) -> PyResult<bool> {
    if active.contains(row.get_item("status")?)? {
        return Ok(false);
    }
    db.run("INSERT INTO mcp_gallery_trash(id, user_id, mcp_job_id, section, media_id, source_media_id, \
        prompt, created, deleted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (row.get_item("id")?,row.get_item("user_id")?,row.get_item("mcp_job_id")?,section,
         row.get_item("media_id")?,source,row.get_item("prompt")?,row.get_item("created")?,clock.call0()?))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_file_reference<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    media: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "INSERT OR IGNORE INTO chat_result_media(chat_id,media_id) VALUES(?,?)",
        (chat, media),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_file_permission<'py>(
    db: &Obj<'py>,
    data: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE chats SET mcp_file_consent = ? WHERE id = ?",
        (data, chat),
    )?;
    Ok(())
}

#[pyfunction]
pub(crate) fn mcp_saved_job<'py>(db: &Obj<'py>, rid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT * FROM mcp_section_jobs WHERE id = ?", (rid,))
}

#[pyfunction]
pub(super) fn mcp_claim_speech_part<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    queue: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "UPDATE mcp_section_jobs SET status = 'saving' WHERE id = ? AND status = 'queued' AND \
        remote_id = ?",
        (rid, queue),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn mcp_wait_speech_part<'py>(
    db: &Obj<'py>,
    remote: &Obj<'py>,
    rid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE mcp_section_jobs SET status = 'queued', remote_id = ? WHERE id = ?",
        (remote, rid),
    )?;
    Ok(())
}

#[pyfunction]
fn mcp_cancel_pending<'py>(db: &Obj<'py>, now: &Obj<'py>, uid: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE mcp_section_jobs SET remote_id=NULL, status='cancelled', finished=? WHERE user_id=? \
        AND (remote_id IS NOT NULL OR status='saving')",
        (now, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_active_owner<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT 1 FROM users WHERE id=? AND disabled=0", (uid,))
}

#[pyfunction]
pub(super) fn mcp_history_exists<'py>(db: &Obj<'py>, rid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT 1 FROM mcp_section_jobs WHERE id = ?", (rid,))
}

#[pyfunction]
pub(super) fn mcp_legacy_transcript<'py>(
    db: &Obj<'py>,
    rid: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT 1 FROM transcripts WHERE id = ? AND user_id = ? AND legacy_result IS NOT NULL",
        (rid, uid),
    )
}

#[pyfunction]
pub(super) fn mcp_deleted_result<'py>(
    db: &Obj<'py>,
    item: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT g.*, j.status, json_extract(j.result, '$.photo.mask_media_id') AS mask_id FROM \
        mcp_gallery_trash g JOIN mcp_section_jobs j ON j.id = g.mcp_job_id WHERE g.id = ? AND \
        g.user_id = ?",
        (item, uid),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_dialog_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_size, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_add_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_trash_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_remove_media, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_end_history, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_budget, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_trash_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_reference, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_file_permission, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_saved_job, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_claim_speech_part, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_wait_speech_part, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cancel_pending, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_active_owner, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_exists, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_legacy_transcript, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_deleted_result, m)?)?;
    Ok(())
}
