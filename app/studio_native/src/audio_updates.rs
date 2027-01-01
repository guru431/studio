//! Editing, recovery and soft deletion of speech and transcript records.
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;

#[pyfunction]
pub(super) fn speech_move_chat<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE speeches SET deleted = ? WHERE user_id = ? AND chat_id = ? AND deleted IS \
        NULL",
        (now, uid, chat),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn speech_move_to_trash<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    speech_id: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE speeches SET deleted = ? WHERE id = ?",
        (now, speech_id),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_rename<'py>(
    db: &Obj<'py>,
    name: &Obj<'py>,
    transcript: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE transcripts SET name = ? WHERE id = ?",
        (name, transcript),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_apply_edits<'py>(
    db: &Obj<'py>,
    edits: &Obj<'py>,
    text: &Obj<'py>,
    transcript: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE transcripts SET edits = ?, text = ? WHERE id = ?",
        (edits, text, transcript),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_restore_text<'py>(
    db: &Obj<'py>,
    text: &Obj<'py>,
    transcript: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE transcripts SET edits = NULL, text = ? WHERE id = ?",
        (text, transcript),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_move_to_trash<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    transcript: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE transcripts SET deleted = ? WHERE id = ?",
        (now, transcript),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_interrupted<'py>(
    db: &Obj<'py>,
    detail: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.run("UPDATE transcripts SET state = 'error', detail = ?, finished = ? WHERE state NOT IN ('done', \
        'error', 'cancelled', 'queued')", (detail, now))?.getattr("rowcount")
}

#[pyfunction]
pub(super) fn transcript_discard_edits<'py>(db: &Obj<'py>, transcript: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE transcripts SET edits = NULL WHERE id = ?",
        (transcript,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_duration<'py>(
    db: &Obj<'py>,
    duration: &Obj<'py>,
    transcript: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE transcripts SET duration = ? WHERE id = ?",
        (duration, transcript),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_legacy_result<'py>(
    db: &Obj<'py>,
    transcript: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT legacy_result FROM transcripts WHERE id = ? AND user_id = ?",
        (transcript, uid),
    )
}

#[pyfunction]
pub(super) fn voice_update_name<'py>(
    db: &Obj<'py>,
    name: &Obj<'py>,
    voice: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<()> {
    db.run(
        "UPDATE voices SET name = ? WHERE id = ? AND user_id = ?",
        (name, voice, uid),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn voice_move_to_trash<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    voice: &Obj<'py>,
) -> PyResult<()> {
    db.run("UPDATE voices SET deleted = ? WHERE id = ?", (now, voice))?;
    Ok(())
}

#[pyfunction]
pub(super) fn voice_medium_location<'py>(
    db: &Obj<'py>,
    medium: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT id, rel_path FROM media WHERE id = ? AND user_id = ?",
        (medium, uid),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(speech_move_chat, m)?)?;
    m.add_function(wrap_pyfunction!(speech_move_to_trash, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_rename, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_apply_edits, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_restore_text, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_move_to_trash, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_interrupted, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_discard_edits, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_duration, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_legacy_result, m)?)?;
    m.add_function(wrap_pyfunction!(voice_update_name, m)?)?;
    m.add_function(wrap_pyfunction!(voice_move_to_trash, m)?)?;
    m.add_function(wrap_pyfunction!(voice_medium_location, m)?)?;
    Ok(())
}
