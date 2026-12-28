"""Эталон переходов очереди и выполнения запросов на соединении владельца."""
from .reference_activity import speech_summary
from .reference_audio_dispatch import (
    audio_source, speech_edit_error, transcript_attachment_query, transcript_retry_selection, transcript_text_query,
)
from .reference_audio_history import speech_notification
from .reference_audio_queue import (
    audio_initial, audio_queue_ahead, audio_resume, audio_stop_plan, audio_unstarted, transcript_completed,
    transcript_insert, transcript_retry,
)
from .reference_audio_updates import voice_medium_location
from .reference_audio_wire import dub_locked
from .reference_narration import voice_catalog
from .reference_speech_history import speech_chat_query, speech_patch
from .reference_speech_records import speech_batch, transcript_attachment_view
from .reference_speech_sources import speech_chat_rows
from .reference_transcript_history import speaker_names
from .reference_voice_editor import voice_activate, voice_insert, voice_query, voice_retirement, voice_sample_query


def audio_waiting_label(db, row, key, queued):
    ahead = db.execute(*audio_queue_ahead(row, key)).fetchone()[0]
    return f"{queued} · {ahead + 1}"


def audio_queue_full(db, dispatch, uid, chat, maximum):
    return db.execute(*dispatch.count(uid, chat)).fetchone()[0] >= maximum


def audio_store_stage(db, dispatch, job, label, now):
    db.execute(*dispatch.stage(job, label, now() if label is not None else None))


def audio_take_next(db, dispatch, uid, state, engine, recording, snapshot):
    epochs, jobs = state
    get, error, create = engine
    now, minutes, dubbing = recording
    while True:
        row = db.execute(*dispatch.pending(uid, True)).fetchone()
        if row is None:
            return None
        epoch, sql, args = dispatch.claim(row, epochs, uid, snapshot)
        stamp = now() if now is not None else None
        if not db.execute(sql, args).rowcount:
            continue
        conn, source = audio_source(row, uid, get, error)
        job = create(**audio_initial(row, uid, conn, source, stamp, minutes, dubbing))
        jobs[job.id] = job
        return epoch, job


def audio_resume_queues(db, dispatch, epochs, snapshot, kick):
    rows = db.execute(dispatch.eligible()).fetchall()
    for uid in audio_resume(rows, epochs, snapshot):
        kick(uid)


def audio_finish_unstarted(jobs, job, interrupted, finish):
    if outcome := audio_unstarted(jobs, job, interrupted):
        finish(job.id, *outcome)
        jobs.pop(job.id)


def audio_cancel_tasks(jobs, runners):
    cancel, wait = audio_stop_plan(jobs, runners is None)
    for task in (*(runners or []), *cancel):
        task.cancel()
    return [*(runners or []), *wait]


def speech_batch_rows(db, dispatch, rows, render):
    return speech_batch(rows, lambda uid: db.execute(*dispatch.pending(uid, False)), render)


def speech_chat_page(db, dispatch, uid, cursor, render, terminal):
    chats = db.execute(*speech_chat_query(uid, *cursor)).fetchall()
    items = []
    for chat in chats:
        rows = speech_chat_rows(db, uid, chat["chat_id"], ValueError)
        entries = speech_batch_rows(db, dispatch, rows, render)
        items.append(speech_summary(rows[0], entries, terminal, False))
    return {"items": items}


def speech_commit_edit(db, uid, row, fields, config, callbacks, error):
    terminal, kept, queued = config
    now, epochs, capture = callbacks
    if refusal := speech_edit_error(row, None, terminal):
        raise error(*refusal)
    db.execute(*speech_patch(row, kept, fields, queued, now()))
    epochs[row["id"]] = capture(uid)


def speech_finish_notice(db, sid, state, failed, send):
    notice = speech_notification(db, sid, state, failed)
    if notice is not None:
        chat, failure = notice
        send("speeches", sid, tag=chat, failed=failure)


def transcript_file_records(db, job, result, new_copy, speakers, text):
    files, outcome = transcript_completed(job, result, new_copy, speakers, text)
    db.executemany("INSERT INTO transcript_files(transcript_id, user_id, media_id) VALUES (?, ?, ?)", files)
    return outcome


def transcript_next_text(db, columns, last):
    row = db.execute(*transcript_text_query(columns, last)).fetchone()
    if row is not None:
        return row["id"], row["user_id"], row["result_media_id"]


def transcript_after_upload(uid, source, restricted, dubbing, checks, busy, error):
    if dub_locked(restricted, dubbing):
        raise error(423, {"code": "screen_locked", "message": "студия заперта"})
    full, alive, active = checks
    if full(uid) or not alive(uid, source):
        raise busy()
    active(uid)


def transcript_new_job(db, uid, engine, record, language, queued, callbacks):
    conn, model, mcp = engine
    name, source, listen = record
    new_id, now, start = callbacks
    tid = new_id().hex
    db.execute(*transcript_insert(tid, uid, conn, model, name, source, queued, now(), language, listen, mcp))
    return start(uid, tid)


def transcript_repeat_job(db, uid, tid, row, body, config, lookup, languages, checks, callbacks, error):
    terminal, queued, media = config
    sections, source_of, active = lookup
    mcp_language, language = languages
    full, busy, alive = checks
    now, start, enqueue = callbacks
    if row["state"] not in terminal:
        raise error(409, {"code": "running", "message": "дождитесь завершения расшифровки или отмените её"})
    source, listen = row["source_media_id"], row["listen_media_id"]
    if not source:
        raise error(404, media.GONE)
    reuse, mcp_source = transcript_retry_selection(row, body.model_fields_set)
    if reuse:
        sections.media_source_item(uid, "transcribe", mcp_source)
        conn, model = None, row["model"]
    else:
        conn, model, mcp_source = source_of(uid, body.mcp, body.connection_id, body.model)
    lang = (mcp_language(body.language if "language" in body.model_fields_set else row["language"])
            if mcp_source else language(body.language))
    sections.require_repeat_target(uid, "transcripts", tid, mcp_source, source, listen)
    if full(uid):
        raise busy()
    if not alive(uid, listen or source):
        raise error(404, media.GONE)
    active(uid)
    if row["state"] in ("error", "cancelled"):
        db.execute(*transcript_retry(tid, uid, conn, model, lang, mcp_source, queued, now()))
        return start(uid, tid)
    return enqueue(uid, conn, model, row["name"], source, lang, listen=listen, mcp_source=mcp_source)


def transcript_suggestions(db, uid, protected):
    rows = db.execute("SELECT edits FROM transcripts WHERE user_id = ? AND deleted IS NULL AND edits IS NOT NULL"
                      f" AND NOT {protected} ORDER BY created DESC LIMIT 100", (uid,))
    return {"items": speaker_names(rows, 100)}


def transcript_chat_file(db, uid, tid, attachment, file, now, estimate):
    name, mid, text = file
    db.execute(*transcript_attachment_query(attachment, uid, name, mid, text, now, tid))
    return transcript_attachment_view(attachment, name, mid, text, estimate)


def voice_add_record(db, uid, vid, sample, media, now, view):
    row, out = view
    db.execute(*voice_insert(vid, uid, *sample, *media, now))
    return out(row(uid, vid))


def voice_listing(db, uid, live):
    return voice_catalog(db.execute(*voice_query(uid, None, live, True)))


def voice_samples_list(db, uid, voice, live):
    return db.execute(*voice_sample_query(uid, voice, None, live, True)).fetchall()


def voice_sample_access(db, uid, voice, ident, live, lookup, error):
    lookup(uid, voice)
    sample = db.execute(*voice_sample_query(uid, voice, ident, live, False)).fetchone()
    if sample is None:
        raise error(404, {"code": "gone", "message": "такого образца нет"})
    return sample


def voice_choose_sample(db, uid, voice, ident, lookup):
    db.execute(*voice_activate(uid, voice, lookup(uid, voice, ident)))


def voice_retire_unused(db, uid, ids, referenced, queue):
    def lookup(mid, owner):
        return voice_medium_location(db, mid, owner)

    rows, keys = voice_retirement(uid, ids, referenced, lookup)
    queue(uid, rows)
    db.executemany("DELETE FROM media WHERE id = ?", keys)
