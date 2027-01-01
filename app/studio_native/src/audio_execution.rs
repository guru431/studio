//! Исполнение очередей озвучки и расшифровки на текущем соединении SQLite.
//! Карта заданий изменяется только после успешного перехода queued -> working.
use crate::{
    activity::speech_summary,
    audio_dispatch::{
        AudioDispatch, audio_source, speech_edit_error, transcript_attachment_query,
        transcript_retry_selection, transcript_text_query,
    },
    audio_history::speech_notification,
    audio_queue::{
        audio_initial, audio_queue_ahead, audio_resume, audio_stop_plan, audio_unstarted,
        transcript_completed, transcript_insert, transcript_retry,
    },
    audio_updates::voice_medium_location,
    audio_wire::dub_locked,
    narration::voice_catalog,
    speech_history::{speech_chat_query, speech_patch},
    speech_records::{render_batch, transcript_attachment_view},
    sqlite::{Db, Obj as V},
    transcript_history::speaker_names,
    voice_editor::{retirement, voice_activate, voice_insert, voice_query, voice_sample_query},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);

fn reject<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
fn audio_waiting_label(
    db: &V<'_>,
    row: &V<'_>,
    key: Option<&str>,
    queued: &str,
) -> PyResult<String> {
    let (sql, args) = audio_queue_ahead(row, key)?;
    let ahead = db.one(&sql, args)?.get_item(0)?.extract::<u64>()?;
    Ok(format!("{queued} · {}", ahead.saturating_add(1)))
}

#[pyfunction]
fn audio_queue_full(
    db: &V<'_>,
    dispatch: PyRef<'_, AudioDispatch>,
    uid: i64,
    chat: &V<'_>,
    maximum: u64,
) -> PyResult<bool> {
    let (sql, args) = dispatch.count(uid, chat)?;
    Ok(db.one(sql, args)?.get_item(0)?.extract::<u64>()? >= maximum)
}

#[pyfunction]
fn audio_store_stage<'py>(
    db: &V<'py>,
    dispatch: PyRef<'_, AudioDispatch>,
    job: &V<'py>,
    label: Option<&V<'py>>,
    now: &V<'py>,
) -> PyResult<()> {
    let stamp = label.map(|_| now.call0()).transpose()?;
    let (sql, args) = dispatch.stage(job, label, stamp.as_ref())?;
    db.run(&sql, args)?;
    Ok(())
}

#[pyfunction]
pub(super) fn audio_take_next<'py>(
    db: &V<'py>,
    dispatch: PyRef<'_, AudioDispatch>,
    uid: &V<'py>,
    state: Pair<'py>,
    engine: Triple<'py>,
    recording: Triple<'py>,
    snapshot: &V<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let py = db.py();
    let (epochs, jobs) = state;
    let (get, error, create) = engine;
    let (now, minutes, dubbing) = recording;
    let owner = uid.extract::<i64>()?;
    let (pending, params) = dispatch.pending(owner, true);
    loop {
        let row = db.one(&pending, params)?;
        if row.is_none() {
            return Ok(None);
        }
        let claim = dispatch.claim(&row, epochs.cast()?, owner, snapshot)?;
        let (epoch, sql, args): (V, String, V) = claim.extract()?;
        let started = if now.is_none() {
            py.None().into_bound(py)
        } else {
            now.call0()?
        };
        if !db.run(&sql, args)?.getattr("rowcount")?.is_truthy()? {
            continue;
        }
        // Уже принятое задание можно закончить и после отзыва общего подключения.
        let (conn, source) = audio_source(&row, owner, &get, &error)?;
        let fields = audio_initial(&row, uid, &conn, &source, &started, &minutes, &dubbing)?;
        let job = create.call((), Some(&fields))?;
        jobs.set_item(job.getattr("id")?, &job)?;
        return Ok(Some((epoch, job)));
    }
}

#[pyfunction]
fn audio_resume_queues(
    db: &V<'_>,
    dispatch: PyRef<'_, AudioDispatch>,
    epochs: &D<'_>,
    snapshot: &V<'_>,
    kick: &V<'_>,
) -> PyResult<()> {
    let rows = db.all(&dispatch.eligible(), ())?;
    for uid in audio_resume(&rows, epochs, snapshot)? {
        kick.call1((uid,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn audio_finish_unstarted(
    jobs: &D<'_>,
    job: &V<'_>,
    interrupted: &str,
    finish: &V<'_>,
) -> PyResult<()> {
    if let Some((state, detail)) = audio_unstarted(jobs, job, interrupted)? {
        let id = job.getattr("id")?;
        finish.call1((&id, state, detail))?;
        jobs.del_item(id)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn audio_cancel_tasks<'py>(jobs: &V<'py>, runners: Option<&L<'py>>) -> PyResult<L<'py>> {
    let (cancel, wait) = audio_stop_plan(jobs, runners.is_none())?;
    let result = PyList::empty(jobs.py());
    if let Some(runners) = runners {
        for task in runners {
            task.call_method0("cancel")?;
            result.append(task)?;
        }
    }
    for task in cancel {
        task.call_method0("cancel")?;
    }
    if runners.is_none() {
        return Ok(wait);
    }
    result.call_method1("extend", (wait,))?;
    Ok(result)
}

#[pyfunction]
fn speech_batch_rows<'py>(
    db: &V<'py>,
    dispatch: PyRef<'_, AudioDispatch>,
    rows: &V<'py>,
    render: &V<'py>,
) -> PyResult<L<'py>> {
    render_batch(
        rows,
        |uid| {
            let (sql, args) = dispatch.pending(uid.extract()?, false);
            db.run(&sql, args)
        },
        render,
    )
}

#[pyfunction]
fn speech_chat_page<'py>(
    db: &V<'py>,
    dispatch: PyRef<'_, AudioDispatch>,
    uid: &V<'py>,
    cursor: Triple<'py>,
    render: &V<'py>,
    terminal: &V<'py>,
) -> PyResult<D<'py>> {
    let py = db.py();
    let (before, ident, limit) = cursor;
    let (page, params) = speech_chat_query(uid, &before, &ident, &limit)?;
    // Вложенный запрос ограничивает число чатов, а не число реплик. Внешний
    // повторяет обе проверки: у чужой или удалённой записи может быть тот же chat_id.
    let query = format!(
        "SELECT s.* FROM speeches s JOIN ({page}) p ON p.chat_id = s.chat_id \
        WHERE s.user_id = ? AND s.deleted IS NULL \
        ORDER BY s.chat_created DESC, s.chat_id DESC, s.created, s.rowid"
    );
    let args = PyList::new(py, params.iter())?;
    args.append(uid)?;
    let rows = db.run(&query, args)?;
    let items = PyList::empty(py);
    let mut pending: Option<V> = None;
    let mut flush = |group: &L<'py>| -> PyResult<()> {
        if group.is_empty() {
            return Ok(());
        }
        let entries = render_batch(
            group,
            |owner| {
                if let Some(rows) = &pending {
                    return Ok(rows.clone());
                }
                let (sql, args) = dispatch.pending(owner.extract()?, false);
                let order = db.all(&sql, args)?;
                pending = Some(order.clone());
                Ok(order)
            },
            render,
        )?;
        items.append(speech_summary(
            &group.get_item(0)?,
            &entries,
            terminal,
            false,
        )?)
    };
    let mut group = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        if !group.is_empty()
            && !group
                .get_item(0)?
                .get_item("chat_id")?
                .eq(row.get_item("chat_id")?)?
        {
            flush(&group)?;
            group = PyList::empty(py);
        }
        group.append(row)?;
    }
    flush(&group)?;
    Ok(obj!(py,"items"=>items))
}

#[pyfunction]
pub(super) fn speech_commit_edit<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    row: &V<'py>,
    fields: &V<'py>,
    config: Triple<'py>,
    callbacks: Triple<'py>,
    error: &V<'py>,
) -> PyResult<()> {
    let (terminal, kept, queued) = config;
    let (now, epochs, capture) = callbacks;
    if let Some(result) = speech_edit_error(row, &db.py().None().into_bound(db.py()), &terminal)? {
        return Err(PyErr::from_value(error.call1(result)?));
    }
    let (sql, args) = speech_patch(row, &kept, fields, &queued, &now.call0()?)?;
    db.run(sql, args)?;
    epochs.set_item(row.get_item("id")?, capture.call1((uid,))?)
}

#[pyfunction]
fn speech_finish_notice(
    db: &V<'_>,
    sid: &V<'_>,
    state: &str,
    failed: &Bound<'_, PySet>,
    send: &V<'_>,
) -> PyResult<()> {
    if let Some((chat, failure)) = speech_notification(db, sid, state, failed)? {
        let opts = obj!(db.py(),"tag"=>chat,"failed"=>failure);
        send.call(("speeches", sid), Some(&opts))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn transcript_file_records<'py>(
    db: &V<'py>,
    job: &V<'py>,
    result: &V<'py>,
    new_copy: &V<'py>,
    speakers: &V<'py>,
    text: &V<'py>,
) -> PyResult<V<'py>> {
    let (files, outcome) = transcript_completed(job, result, new_copy, speakers, text)?;
    db.batch(
        "INSERT INTO transcript_files(transcript_id, user_id, media_id) VALUES (?, ?, ?)",
        files,
    )?;
    Ok(outcome)
}

#[pyfunction]
pub(super) fn transcript_next_text<'py>(
    db: &V<'py>,
    columns: &str,
    last: V<'py>,
) -> PyResult<Option<Triple<'py>>> {
    let (sql, args) = transcript_text_query(columns, last);
    let row = db.one(&sql, args)?;
    if row.is_none() {
        return Ok(None);
    }
    Ok(Some((
        row.get_item("id")?,
        row.get_item("user_id")?,
        row.get_item("result_media_id")?,
    )))
}

#[pyfunction]
pub(super) fn transcript_after_upload(
    uid: &V<'_>,
    source: &V<'_>,
    restricted: &V<'_>,
    dubbing: bool,
    checks: Triple<'_>,
    busy: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if dub_locked(restricted, dubbing)? {
        return reject(error, 423, "screen_locked", "студия заперта");
    }
    let (full, alive, active) = checks;
    if full.call1((uid,))?.is_truthy()? || !alive.call1((uid, source))?.is_truthy()? {
        return Err(PyErr::from_value(busy.call0()?));
    }
    active.call1((uid,))?;
    Ok(())
}

#[pyfunction]
fn transcript_new_job<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    engine: Triple<'py>,
    record: Triple<'py>,
    language: &V<'py>,
    queued: &V<'py>,
    callbacks: Triple<'py>,
) -> PyResult<V<'py>> {
    let (conn, model, mcp) = engine;
    let (name, source, listen) = record;
    let (new_id, now, start) = callbacks;
    let tid = new_id.call0()?.getattr("hex")?;
    let (sql, args) = transcript_insert(
        &tid,
        uid,
        &conn,
        &model,
        &name,
        &source,
        queued,
        &now.call0()?,
        language,
        &listen,
        &mcp,
    )?;
    db.run(sql, args)?;
    start.call1((uid, tid))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn transcript_repeat_job<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    tid: &V<'py>,
    row: &V<'py>,
    body: &V<'py>,
    config: Triple<'py>,
    lookup: Triple<'py>,
    languages: Pair<'py>,
    checks: Triple<'py>,
    callbacks: Triple<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = db.py();
    let (terminal, queued, media) = config;
    let (sections, source_of, active) = lookup;
    let (mcp_language, language) = languages;
    let (full, busy, alive) = checks;
    let (now, start, enqueue) = callbacks;
    if !terminal.contains(row.get_item("state")?)? {
        return reject(
            error,
            409,
            "running",
            "дождитесь завершения расшифровки или отмените её",
        );
    }
    let source = row.get_item("source_media_id")?;
    let listen = row.get_item("listen_media_id")?;
    let gone = || {
        error
            .call1((404, media.getattr("GONE")?))
            .map(PyErr::from_value)
    };
    if !source.is_truthy()? {
        return Err(gone()?);
    }
    let fields = body.getattr("model_fields_set")?;
    let (reuse, previous) = transcript_retry_selection(row, &fields)?;
    let (conn, model, mcp): Triple = if reuse {
        let selected = previous.unwrap_or_else(|| py.None().into_bound(py));
        sections.call_method1("media_source_item", (uid, "transcribe", &selected))?;
        (py.None().into_bound(py), row.get_item("model")?, selected)
    } else {
        source_of
            .call1((
                uid,
                body.getattr("mcp")?,
                body.getattr("connection_id")?,
                body.getattr("model")?,
            ))?
            .extract()?
    };
    let lang = if mcp.is_truthy()? {
        let value = if fields.contains("language")? {
            body.getattr("language")?
        } else {
            row.get_item("language")?
        };
        mcp_language.call1((value,))?
    } else {
        language.call1((body.getattr("language")?,))?
    };
    sections.call_method1(
        "require_repeat_target",
        (uid, "transcripts", tid, &mcp, &source, &listen),
    )?;
    if full.call1((uid,))?.is_truthy()? {
        return Err(PyErr::from_value(busy.call0()?));
    }
    let medium = if listen.is_truthy()? {
        &listen
    } else {
        &source
    };
    if !alive.call1((uid, medium))?.is_truthy()? {
        return Err(gone()?);
    }
    active.call1((uid,))?;
    let state = row.get_item("state")?;
    if state.eq("error")? || state.eq("cancelled")? {
        let (sql, args) =
            transcript_retry(tid, uid, &conn, &model, &lang, &mcp, &queued, &now.call0()?)?;
        db.run(sql, args)?;
        return start.call1((uid, tid));
    }
    // Завершённый результат остаётся доступен, пока идёт новая попытка.
    let opts = obj!(py,"listen"=>listen,"mcp_source"=>mcp);
    enqueue.call(
        (uid, conn, model, row.get_item("name")?, source, lang),
        Some(&opts),
    )
}

#[pyfunction]
fn transcript_suggestions<'py>(db: &V<'py>, uid: i64, protected: &str) -> PyResult<D<'py>> {
    let sql = format!(
        "SELECT edits FROM transcripts WHERE user_id = ? AND deleted IS NULL AND edits IS NOT NULL \
                      AND NOT {protected} ORDER BY created DESC LIMIT 100"
    );
    let names = speaker_names(&db.run(&sql, (uid,))?, 100)?;
    Ok(obj!(db.py(),"items"=>names))
}

#[pyfunction]
pub(super) fn transcript_chat_file<'py>(
    db: &V<'py>,
    uid: i64,
    tid: &V<'py>,
    attachment: &V<'py>,
    file: Triple<'py>,
    now: &V<'py>,
    estimate: &V<'py>,
) -> PyResult<D<'py>> {
    let (name, mid, text) = file;
    let (sql, args) = transcript_attachment_query(attachment, uid, &name, &mid, &text, now, tid)?;
    db.run(sql, args)?;
    transcript_attachment_view(attachment, &name, &mid, &text, estimate)
}

#[pyfunction]
pub(super) fn voice_add_record<'py>(
    db: &V<'py>,
    uid: i64,
    vid: &V<'py>,
    sample: Pair<'py>,
    media: Pair<'py>,
    now: &V<'py>,
    view: Pair<'py>,
) -> PyResult<V<'py>> {
    let (title, text) = sample;
    let (mid, duration) = media;
    let (sql, args) = voice_insert(vid, uid, &title, &text, &mid, &duration, now)?;
    db.run(sql, args)?;
    let (row, out) = view;
    out.call1((row.call1((uid, vid))?,))
}

#[pyfunction]
fn voice_listing<'py>(db: &V<'py>, uid: i64, live: &str) -> PyResult<D<'py>> {
    let (sql, args) = voice_query(uid, &db.py().None().into_bound(db.py()), live, true)?;
    voice_catalog(&db.run(&sql, args)?)
}

#[pyfunction]
fn voice_samples_list<'py>(db: &V<'py>, uid: i64, voice: &V<'py>, live: &str) -> PyResult<V<'py>> {
    let (sql, args) =
        voice_sample_query(uid, voice, &db.py().None().into_bound(db.py()), live, true)?;
    db.all(&sql, args)
}

#[pyfunction]
fn voice_sample_access<'py>(
    db: &V<'py>,
    uid: i64,
    voice: &V<'py>,
    id: &V<'py>,
    live: &str,
    lookup: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    lookup.call1((uid, voice))?;
    let (sql, args) = voice_sample_query(uid, voice, id, live, false)?;
    let sample = db.one(&sql, args)?;
    if sample.is_none() {
        return reject(error, 404, "gone", "такого образца нет");
    }
    Ok(sample)
}

#[pyfunction]
fn voice_choose_sample(
    db: &V<'_>,
    uid: i64,
    voice: &V<'_>,
    id: &V<'_>,
    lookup: &V<'_>,
) -> PyResult<()> {
    let sample = lookup.call1((uid, voice, id))?;
    let (sql, args) = voice_activate(uid, voice, &sample)?;
    db.run(sql, args)?;
    Ok(())
}

#[pyfunction]
pub(super) fn voice_retire_unused<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    ids: &V<'py>,
    referenced: &V<'py>,
    queue: &V<'py>,
) -> PyResult<()> {
    let (rows, keys) = retirement(uid.extract()?, ids, referenced, |mid| {
        voice_medium_location(db, mid, uid)
    })?;
    queue.call1((uid, rows))?;
    db.batch("DELETE FROM media WHERE id = ?", keys)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(audio_waiting_label, m)?)?;
    m.add_function(wrap_pyfunction!(audio_queue_full, m)?)?;
    m.add_function(wrap_pyfunction!(audio_store_stage, m)?)?;
    m.add_function(wrap_pyfunction!(audio_take_next, m)?)?;
    m.add_function(wrap_pyfunction!(audio_resume_queues, m)?)?;
    m.add_function(wrap_pyfunction!(audio_finish_unstarted, m)?)?;
    m.add_function(wrap_pyfunction!(audio_cancel_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(speech_batch_rows, m)?)?;
    m.add_function(wrap_pyfunction!(speech_chat_page, m)?)?;
    m.add_function(wrap_pyfunction!(speech_commit_edit, m)?)?;
    m.add_function(wrap_pyfunction!(speech_finish_notice, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_file_records, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_next_text, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_after_upload, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_new_job, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_repeat_job, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_suggestions, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_chat_file, m)?)?;
    m.add_function(wrap_pyfunction!(voice_add_record, m)?)?;
    m.add_function(wrap_pyfunction!(voice_listing, m)?)?;
    m.add_function(wrap_pyfunction!(voice_samples_list, m)?)?;
    m.add_function(wrap_pyfunction!(voice_sample_access, m)?)?;
    m.add_function(wrap_pyfunction!(voice_choose_sample, m)?)?;
    m.add_function(wrap_pyfunction!(voice_retire_unused, m)?)?;
    Ok(())
}
