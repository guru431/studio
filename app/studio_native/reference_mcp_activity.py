"""Сохранение медиа диалога, очереди заданий и истории результатов MCP."""
from .reference_agent_json import json_encode
from .reference_mcp_session import mcp_chat_media


def mcp_dialog_media(db, chat):
    rows = db.execute("SELECT id, name, mime, size, created FROM chat_media WHERE chat_id = ?"
                      " AND deleted IS NULL ORDER BY created, rowid", (chat,))
    return mcp_chat_media(rows)


def mcp_media_size(db, media):
    return db.execute("SELECT size FROM media WHERE id = ?", (media,)).fetchone()[0]


def mcp_add_media(db, uid, chat, file, uuid, clock):
    name, mime, media = file
    size = mcp_media_size(db, media)
    item, now = uuid().hex, clock()
    db.execute("INSERT INTO chat_media(id, chat_id, user_id, name, mime, size, media_id, created)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (item, chat, uid, name, mime, size, media, now))
    return {"id": item, "name": name, "mime": mime, "size": size, "created": now}


def mcp_trash_media(db, uid, chat, id, busy, clock):
    item = db.execute("SELECT 1 FROM chat_media WHERE id = ? AND chat_id = ? AND user_id = ? AND deleted IS NULL",
                      (id, chat, uid)).fetchone()
    if item is None:
        return False
    busy(chat)
    db.execute("UPDATE chat_media SET deleted = ? WHERE id = ?", (clock(), id))
    return True


def mcp_remove_media(db, uid, id):
    item = db.execute("SELECT chat_id, media_id FROM chat_media WHERE id = ? AND user_id = ?", (id, uid)).fetchone()
    if item is not None:
        db.execute("DELETE FROM chat_media WHERE id = ?", (id,))
    return item


def mcp_end_history(db, rid, status, error, now):
    row = db.execute("UPDATE mcp_section_jobs SET status = ?, error = ?, remote_id = NULL, finished = ?,"
                     " result = CASE WHEN section = 'speech' THEN json_remove(result, '$.speech_batch') ELSE result END"
                     " WHERE id = ? RETURNING section", (status, error, now, rid)).fetchone()
    return row is not None and row["section"] == "transcribe"


def mcp_retry_budget(db, uid, media, maximum):
    return maximum - db.execute(
        "SELECT coalesce(sum(size), 0) FROM media WHERE user_id = ? AND id IN (SELECT value FROM json_each(?))",
        (uid, json_encode(media))).fetchone()[0]


def mcp_trash_gallery(db, row, section, source, active, clock):
    if row["status"] in active:
        return False
    db.execute("INSERT INTO mcp_gallery_trash(id, user_id, mcp_job_id, section, media_id, source_media_id,"
               " prompt, created, deleted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (row["id"], row["user_id"], row["mcp_job_id"], section, row["media_id"], source,
                row["prompt"], row["created"], clock()))
    return True


def mcp_file_reference(db, chat, media):
    db.execute(
        "INSERT OR IGNORE INTO chat_result_media(chat_id,media_id) VALUES(?,?)",
        (chat, media))


def mcp_file_permission(db, data, chat):
    db.execute("UPDATE chats SET mcp_file_consent = ? WHERE id = ?", (data, chat))


def mcp_saved_job(db, rid):
    return db.execute("SELECT * FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone()


def mcp_claim_speech_part(db, rid, queue):
    return db.execute(
        "UPDATE mcp_section_jobs SET status = 'saving' WHERE id = ? AND status = 'queued' AND "
        "remote_id = ?",
        (rid, queue)).rowcount


def mcp_wait_speech_part(db, remote, rid):
    db.execute(
        "UPDATE mcp_section_jobs SET status = 'queued', remote_id = ? WHERE id = ?",
        (remote, rid))


def mcp_cancel_pending(db, now, uid):
    db.execute(
        "UPDATE mcp_section_jobs SET remote_id=NULL, status='cancelled', finished=? WHERE user_id=? "
        "AND (remote_id IS NOT NULL OR status='saving')",
        (now, uid))


def mcp_active_owner(db, uid):
    return db.execute("SELECT 1 FROM users WHERE id=? AND disabled=0", (uid,)).fetchone()


def mcp_history_exists(db, rid):
    return db.execute("SELECT 1 FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone()


def mcp_legacy_transcript(db, rid, uid):
    return db.execute(
        "SELECT 1 FROM transcripts WHERE id = ? AND user_id = ? AND legacy_result IS NOT NULL",
        (rid, uid)).fetchone()


def mcp_deleted_result(db, item, uid):
    return db.execute(
        "SELECT g.*, j.status, json_extract(j.result, '$.photo.mask_media_id') AS mask_id FROM "
        "mcp_gallery_trash g JOIN mcp_section_jobs j ON j.id = g.mcp_job_id WHERE g.id = ? AND "
        "g.user_id = ?",
        (item, uid)).fetchone()
