//! Черновики вложений, ссылки на распознавание и уборка пустых диалогов.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn dialog_add_upload<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
    file: (Obj<'py>, Obj<'py>, Obj<'py>),
    text: &Obj<'py>,
    now: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (kind, name, media) = file;
    let chars = if text.is_truthy()? { text.len()? } else { 0 };
    db.run("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created, cleaner_used) \
        VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",(id,uid,&kind,&name,&media,text,chars,now,protected))?;
    Ok(obj!(db.py(),"id"=>id,"kind"=>kind,"name"=>name,"chars"=>chars,"media_id"=>media))
}

#[pyfunction]
fn dialog_rescan<'py>(
    db: &Obj<'py>,
    uid: i64,
    attachment: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if db
        .one(
            "SELECT 1 FROM attachments WHERE id = ? AND user_id = ?",
            (attachment, uid),
        )?
        .is_none()
    {
        return Ok(None);
    }
    // Пустой список — вложение на месте, но скана больше нет.
    db.all(
        "SELECT id FROM scans WHERE user_id = ? AND attachment_id = ? AND deleted IS NULL \
        ORDER BY created DESC, rowid DESC LIMIT 1",
        (uid, attachment),
    )
    .map(Some)
}

#[pyfunction]
fn dialog_sweep_uploads<'py>(db: &Obj<'py>, now: &Obj<'py>, ttl: f64) -> PyResult<Obj<'py>> {
    db.run(
        "DELETE FROM chat_daily_usage WHERE created < ?",
        (now.call0()?.extract::<f64>()? - 7. * 86400.,),
    )?;
    db.all(
        "SELECT * FROM attachments WHERE message_id IS NULL AND created < ?",
        (now.call0()?.extract::<f64>()? - ttl,),
    )
}

#[pyfunction]
fn dialog_unread_uploads<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    target: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let rows = db.run(
        "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id \
        WHERE m.chat_id = ? AND m.unchosen = 0 AND (m.created, m.rowid) < (?, ?) \
        AND a.kind = 'document' AND a.text IS NULL",
        (chat, target.get_item("created")?, target.get_item("rowid")?),
    )?;
    let unread = PyList::empty(db.py());
    for row in rows.try_iter()? {
        unread.append(row?.get_item("id")?)?;
    }
    Ok(unread)
}

#[pyfunction]
pub(super) fn dialog_flag_upload<'py>(db: &Obj<'py>, attachment: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE attachments SET cleaner_used = 1 WHERE id = ?",
        (attachment,),
    )?;
    Ok(())
}

#[pyfunction]
fn dialog_drop_upload<'py>(db: &Obj<'py>, attachment: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM attachments WHERE id = ? AND message_id IS NULL",
        (attachment,),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
fn dialog_find_upload<'py>(
    db: &Obj<'py>,
    attachment: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM attachments WHERE id = ? AND user_id = ?",
        (attachment, uid),
    )
}

#[pyfunction]
fn dialog_sweep_empty<'py>(db: &Obj<'py>, cutoff: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM chats WHERE title IS NULL AND updated < ? AND NOT EXISTS (SELECT 1 FROM \
        messages m WHERE m.chat_id = chats.id)",
        (cutoff,),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
fn dialog_preview_guard<'py>(db: &Obj<'py>, chat: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT protected_used FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid),
    )
}

#[pyfunction]
fn dialog_preview_file<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    attachment: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT a.name, a.media_id, media.mime FROM attachments a JOIN messages msg ON msg.id = \
        a.message_id JOIN media ON media.id = a.media_id AND media.user_id = a.user_id WHERE \
        msg.chat_id = ? AND a.id = ? AND a.user_id = ?",
        (chat, attachment, uid),
    )
}

#[pyfunction]
fn dialog_export_file<'py>(db: &Obj<'py>, media: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT download_name,rel_path,size,created FROM media WHERE id=? AND user_id=?",
        (media, uid),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_add_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_rescan, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_sweep_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_unread_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_flag_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_drop_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_find_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_sweep_empty, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_preview_guard, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_preview_file, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_export_file, m)?)?;
    Ok(())
}
