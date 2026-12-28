"""Запись результатов речи, восстановление очереди, перенос прежних расшифровок."""
from .reference_audio_dispatch import speech_pending, speech_read_route, transcript_file_query, transcript_legacy_query
from .reference_audio_queue import audio_finish, audio_queue_drop, transcript_media
from .reference_narration import voice_first
from .reference_speech_history import speech_origin
from .reference_speech_records import speech_notice, transcript_legacy_values, transcript_stored
from .reference_transcript_history import legacy_transcript


def audio_settle(db, ident, status, detail, now, extra, note):
    row = None
    if note is not None:
        row = db.execute("SELECT previous, previous_media_id FROM speeches WHERE id = ?", (ident,)).fetchone()
    sql, args, dropped = audio_finish(ident, status, detail, now, extra, row, note)
    changed = db.execute(sql, args).rowcount
    return bool(changed), dropped if changed else None


def audio_cancel_queued(db, speech, uid, ident, chat, finish):
    rows = db.execute(*audio_queue_drop(speech, uid, ident, chat)).fetchall()
    for (wid,) in rows:
        finish(wid, "cancelled", "отменено")
    return len(rows)


def speech_interrupted(db, message, now, note):
    rows = db.execute("SELECT id FROM speeches WHERE state NOT IN ('done', 'error', 'cancelled', 'queued')"
                      " AND finished IS NULL").fetchall()
    return sum(audio_settle(db, row["id"], "error", message, now(), {}, note)[0] for row in rows)


def speech_notification(db, sid, state, failures):
    row = db.execute("SELECT user_id, chat_id FROM speeches WHERE id = ?", (sid,)).fetchone()
    if row is not None:
        chat, query = speech_pending(row, sid)
        pending = query and db.execute(*query).fetchone()
        failed = speech_notice(failures, chat, state, bool(pending))
        if failed is not None:
            return chat, failed


def speech_sample(db, uid, last):
    if last is not None:
        found = db.execute("SELECT name FROM voices WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (last["voice"], uid)).fetchone()
        if found is not None:
            return last["voice"], found["name"]
    rows = db.execute("SELECT id, name FROM voices WHERE user_id = ? AND deleted IS NULL", (uid,)).fetchall()
    return voice_first(rows) if rows else None


def speech_dialog(db, uid, origin):
    answer, dialog = speech_origin(uid, origin)
    return speech_read_route(db.execute(*answer).fetchone(), db.execute(*dialog).fetchone())


def speech_purge(db, uid, sid):
    row = db.execute("SELECT media_id FROM speeches WHERE id = ? AND user_id = ?", (sid, uid)).fetchone()
    if row is not None:
        db.execute("DELETE FROM chat_shares WHERE item_kind = 'speeches' AND item_id = ? AND user_id = ?", (sid, uid))
        db.execute("DELETE FROM speeches WHERE id = ? AND user_id = ?", (sid, uid))
    return row


def transcript_import(db, rid, maximum, invalid):
    for row in db.execute(*transcript_legacy_query(rid)):
        saved, valid = transcript_stored(row["result"])
        if not valid:
            invalid(row["id"])
        files = db.execute(*transcript_file_query(row, True)).fetchall()
        item = legacy_transcript(row, saved, valid, files, maximum)
        db.execute("INSERT INTO transcripts(id, user_id, model, name, source_media_id, listen_media_id, speakers,"
                   " state, detail, created, finished, text, mcp_source, legacy_result)"
                   " VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?)", transcript_legacy_values(row, item))
        db.executemany("INSERT INTO transcript_files(transcript_id, user_id, media_id) VALUES (?, ?, ?)",
                       item["attachments"])


def transcript_backfill(db, tid, result, text_of):
    fresh = db.execute("SELECT edits FROM transcripts WHERE id = ?", (tid,)).fetchone()
    if fresh is None:
        return 0
    text = text_of(fresh, result)
    return db.execute("UPDATE transcripts SET text = ? WHERE id = ? AND text IS NOT ?", (text, tid, text)).rowcount


def transcript_playback(db, uid, row):
    listen = row["listen_media_id"]
    if row["source_media_id"] and listen:
        stored = db.execute("SELECT size FROM media WHERE id = ? AND user_id = ? AND mime = 'audio/mpeg'",
                            (listen, uid)).fetchone()
        if stored is not None:
            return listen, stored["size"]


def transcript_detach(db, uid, tid, source, listen, referenced):
    if source != listen:
        updated = db.execute("UPDATE transcripts SET source_media_id = ? WHERE id = ? AND user_id = ?", (listen, tid, uid))
        return bool(updated.rowcount) and not referenced(uid, source)
    return False


def transcript_purge(db, uid, tid):
    row = db.execute("SELECT source_media_id, result_media_id, listen_media_id, legacy_result IS NOT NULL AS legacy"
                     " FROM transcripts WHERE id = ? AND user_id = ?", (tid, uid)).fetchone()
    if row is None:
        return None
    extras = db.execute("SELECT media_id FROM transcript_files WHERE transcript_id = ? AND user_id = ?",
                        (tid, uid)).fetchall()
    if row["legacy"]:
        db.execute("DELETE FROM mcp_section_jobs WHERE id = ? AND user_id = ? AND section = 'transcribe'", (tid, uid))
    db.execute("DELETE FROM transcripts WHERE id = ? AND user_id = ?", (tid, uid))
    return transcript_media(row, extras)
