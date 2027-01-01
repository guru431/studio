//! Завершение заданий речи и восстановление истории через открытое соединение Studio.
use crate::audio_dispatch::{
    speech_pending, speech_read_route, transcript_file_query, transcript_legacy_query,
};
use crate::audio_queue::{audio_finish, audio_queue_drop, transcript_media};
use crate::narration::voice_first;
use crate::speech_history::speech_origin;
use crate::speech_records::{speech_notice, transcript_legacy_values, transcript_stored};
use crate::sqlite::{Db, Obj};
use crate::transcript_history::legacy_transcript;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyTuple};

#[pyfunction]
pub(super) fn audio_settle<'py>(
    db: &Obj<'py>,
    ident: &Obj<'py>,
    status: &str,
    detail: &str,
    now: f64,
    extra: &Bound<'py, PyDict>,
    note: Option<&str>,
) -> PyResult<(bool, Option<Obj<'py>>)> {
    let previous = if note.is_some() {
        db.one(
            "SELECT previous, previous_media_id FROM speeches WHERE id = ?",
            (ident,),
        )?
    } else {
        db.py().None().into_bound(db.py())
    };
    let (sql, args, dropped) = audio_finish(ident, status, detail, now, extra, &previous, note)?;
    let changed = db.run(&sql, args)?.getattr("rowcount")?.is_truthy()?;
    Ok((changed, dropped.filter(|_| changed)))
}

#[pyfunction]
fn audio_cancel_queued(
    db: &Obj<'_>,
    speech: bool,
    uid: &Obj<'_>,
    ident: &Obj<'_>,
    chat: &Obj<'_>,
    finish: &Obj<'_>,
) -> PyResult<usize> {
    let (sql, args) = audio_queue_drop(speech, uid, ident, chat)?;
    // Завершение изменяет состав очереди. Сначала фиксируем полный набор id.
    let rows = db.all(&sql, args)?;
    for item in rows.try_iter()? {
        finish.call1((item?.get_item(0)?, "cancelled", "отменено"))?;
    }
    rows.len()
}

#[pyfunction]
pub(super) fn speech_interrupted(
    db: &Obj<'_>,
    message: &str,
    now: &Obj<'_>,
    note: &str,
) -> PyResult<usize> {
    let rows = db.all("SELECT id FROM speeches WHERE state NOT IN ('done', 'error', 'cancelled', 'queued') AND finished IS NULL", ())?;
    let mut count = 0;
    for row in rows.try_iter()? {
        let (changed, _) = audio_settle(
            db,
            &row?.get_item("id")?,
            "error",
            message,
            now.call0()?.extract()?,
            &PyDict::new(db.py()),
            Some(note),
        )?;
        count += usize::from(changed);
    }
    Ok(count)
}

#[pyfunction]
pub(super) fn speech_notification<'py>(
    db: &Obj<'py>,
    sid: &Obj<'py>,
    state: &str,
    failures: &Bound<'py, PySet>,
) -> PyResult<Option<(Obj<'py>, bool)>> {
    let row = db.one("SELECT user_id, chat_id FROM speeches WHERE id = ?", (sid,))?;
    if row.is_none() {
        return Ok(None);
    }
    let (chat, query) = speech_pending(&row, sid)?;
    let pending = match query {
        Some(q) => db
            .call_method1("execute", q.cast::<PyTuple>()?)?
            .call_method0("fetchone")?
            .is_truthy()?,
        None => false,
    };
    Ok(speech_notice(failures, &chat, state, pending)?.map(|failed| (chat, failed)))
}

#[pyfunction]
pub(super) fn speech_sample<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    last: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    if !last.is_none() {
        let voice = last.get_item("voice")?;
        let found = db.one(
            "SELECT name FROM voices WHERE id = ? AND user_id = ? AND deleted IS NULL",
            (&voice, uid),
        )?;
        if !found.is_none() {
            return Ok(Some((voice, found.get_item("name")?)));
        }
    }
    let rows = db.all(
        "SELECT id, name FROM voices WHERE user_id = ? AND deleted IS NULL",
        (uid,),
    )?;
    if rows.is_truthy()? {
        Ok(Some(voice_first(&rows)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn speech_dialog<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    origin: &Obj<'py>,
) -> PyResult<(Option<Obj<'py>>, bool)> {
    let queries = speech_origin(uid, origin)?;
    let one = |index: usize| {
        db.call_method1("execute", queries.get_item(index)?.cast::<PyTuple>()?)?
            .call_method0("fetchone")
    };
    speech_read_route(&one(0)?, &one(1)?)
}

#[pyfunction]
pub(super) fn speech_purge<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    sid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = db.one(
        "SELECT media_id FROM speeches WHERE id = ? AND user_id = ?",
        (sid, uid),
    )?;
    if !row.is_none() {
        db.run(
            "DELETE FROM chat_shares WHERE item_kind = 'speeches' AND item_id = ? AND user_id = ?",
            (sid, uid),
        )?;
        db.run(
            "DELETE FROM speeches WHERE id = ? AND user_id = ?",
            (sid, uid),
        )?;
    }
    Ok(row)
}

#[pyfunction]
fn transcript_import(
    db: &Obj<'_>,
    rid: &Obj<'_>,
    maximum: usize,
    invalid: &Obj<'_>,
) -> PyResult<()> {
    let (sql, args) = transcript_legacy_query(rid)?;
    for row in db.run(&sql, args)?.try_iter()? {
        let row = row?;
        let (saved, valid) = transcript_stored(&row.get_item("result")?)?;
        if !valid {
            invalid.call1((row.get_item("id")?,))?;
        }
        let (sql, args) = transcript_file_query(&row, true)?;
        let files = db.all(sql, args)?;
        let item = legacy_transcript(&row, &saved, valid, files.cast()?, maximum)?;
        db.run("INSERT INTO transcripts(id, user_id, model, name, source_media_id, listen_media_id, speakers, \
            state, detail, created, finished, text, mcp_source, legacy_result) \
            VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?)", transcript_legacy_values(&row,&item)?)?;
        db.batch(
            "INSERT INTO transcript_files(transcript_id, user_id, media_id) VALUES (?, ?, ?)",
            item.as_any().get_item("attachments")?,
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_backfill(
    db: &Obj<'_>,
    tid: &Obj<'_>,
    result: &Obj<'_>,
    text_of: &Obj<'_>,
) -> PyResult<usize> {
    // Файл уже прочитан в потоке. С момента чтения могли появиться правки или исчезнуть запись.
    let fresh = db.one("SELECT edits FROM transcripts WHERE id = ?", (tid,))?;
    if fresh.is_none() {
        return Ok(0);
    }
    let text = text_of.call1((fresh, result))?;
    db.run(
        "UPDATE transcripts SET text = ? WHERE id = ? AND text IS NOT ?",
        (&text, tid, &text),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn transcript_playback<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let listen = row.get_item("listen_media_id")?;
    if row.get_item("source_media_id")?.is_truthy()? && listen.is_truthy()? {
        let stored = db.one(
            "SELECT size FROM media WHERE id = ? AND user_id = ? AND mime = 'audio/mpeg'",
            (&listen, uid),
        )?;
        if !stored.is_none() {
            return Ok(Some((listen, stored.get_item("size")?)));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn transcript_detach(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    tid: &Obj<'_>,
    source: &Obj<'_>,
    listen: &Obj<'_>,
    referenced: &Obj<'_>,
) -> PyResult<bool> {
    if source.eq(listen)? {
        return Ok(false);
    }
    let updated = db.run(
        "UPDATE transcripts SET source_media_id = ? WHERE id = ? AND user_id = ?",
        (listen, tid, uid),
    )?;
    Ok(updated.getattr("rowcount")?.is_truthy()?
        && !referenced.call1((uid, source))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn transcript_purge<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    tid: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PySet>>> {
    let row = db.one("SELECT source_media_id, result_media_id, listen_media_id, legacy_result IS NOT NULL AS legacy \
        FROM transcripts WHERE id = ? AND user_id = ?", (tid,uid))?;
    if row.is_none() {
        return Ok(None);
    }
    let extras = db.all(
        "SELECT media_id FROM transcript_files WHERE transcript_id = ? AND user_id = ?",
        (tid, uid),
    )?;
    if row.get_item("legacy")?.is_truthy()? {
        db.run(
            "DELETE FROM mcp_section_jobs WHERE id = ? AND user_id = ? AND section = 'transcribe'",
            (tid, uid),
        )?;
    }
    db.run(
        "DELETE FROM transcripts WHERE id = ? AND user_id = ?",
        (tid, uid),
    )?;
    Ok(Some(transcript_media(&row, &extras)?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_settle, m)?)?;
    m.add_function(wrap_pyfunction!(audio_cancel_queued, m)?)?;
    m.add_function(wrap_pyfunction!(speech_interrupted, m)?)?;
    m.add_function(wrap_pyfunction!(speech_notification, m)?)?;
    m.add_function(wrap_pyfunction!(speech_sample, m)?)?;
    m.add_function(wrap_pyfunction!(speech_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(speech_purge, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_import, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_backfill, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_playback, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_detach, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_purge, m)?)?;
    Ok(())
}
