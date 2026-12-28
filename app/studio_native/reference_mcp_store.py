"""Эталон подготовки, сопровождения и сохранения заданий разделов MCP."""
from .reference_agent_json import json_decode, json_encode
from .reference_arguments import history_view
from .reference_mcp_catalogue import mcp_history_query, mcp_retry_update, mcp_retry_finish
from .reference_mcp_delivery import mcp_run_arguments, mcp_speech_parts
from .reference_mcp_exchange import mcp_entry
from .reference_mcp_pipeline import mcp_history_page, mcp_job_status
from .reference_mcp_work import (
    mcp_run_files, mcp_history_start, mcp_track_files, mcp_history_delete, mcp_gallery_delete, mcp_gallery_update,
)

_LINK = "INSERT INTO mcp_section_files(job_id, user_id, media_id) VALUES (?, ?, ?)"


def mcp_prepare_run(tools, body, replay, long_speech, limits, select):
    tool = mcp_entry(tools, "name", body.tool, False)
    if tool is None:
        return "tool"
    args = mcp_run_arguments(tool, body.arguments, body.files, replay)
    select(tool, args)
    invalid = mcp_run_files(body.files, tool, args, body.voice_id)
    if invalid is not None:
        return invalid
    parts = []
    if long_speech and "text" in args:
        parts = mcp_speech_parts(tool, args["text"], *limits)
        if parts is None:
            return "parts"
        if parts:
            args["text"] = parts[0]
    if body.voice_id:
        for key in ("voice", "reference_artifact_id"):
            args.pop(key, None)
    return tool, args, parts


def mcp_record_begin(db, rid, session, labels, output, context, files):
    db.execute(*mcp_history_start(rid, session, labels, output, *context))
    db.executemany(_LINK, mcp_track_files(rid, session.uid, *files))


def mcp_download_context(db, rid, limit):
    row = db.execute("SELECT result, tool FROM mcp_section_jobs WHERE id = ?", (rid,)).fetchone()
    previous = json_decode(row["result"]) if row["result"] else {}
    batch = bool(previous.get("speech_batch"))
    if batch:
        limit -= db.execute(
            "SELECT COALESCE(SUM(m.size), 0) FROM mcp_section_files f JOIN media m ON m.id = f.media_id WHERE f.job_id = ?",
            (rid,)).fetchone()[0]
    return row["tool"], previous, batch, limit


def mcp_record_download(db, uid, rid, section, result, files, handlers):
    output, previous, status, words = result
    media_ids, missing = files
    store, queue, finish = handlers
    db.executemany(_LINK, ((rid, uid, mid) for mid in media_ids))
    if (section == "translate" and previous.get("translate") and output["text"].strip()
            and not output["files"] and not missing):
        if store(uid, rid, previous["translate"], output["text"]):
            output["translation_id"] = rid
    db.execute("UPDATE mcp_section_jobs SET result = ? WHERE id = ?", (json_encode(output, ensure_ascii=False), rid))
    if "speech_batch" in output:
        db.execute("UPDATE mcp_section_jobs SET status = 'queued', remote_id = ? WHERE id = ?", (queue, rid))
    else:
        finish(rid, status, words)


def mcp_record_state(db, rid, job, active, finish):
    result = mcp_job_status(job, active)
    status = result["status"]
    if status is not None:
        if result["active"]:
            db.execute("UPDATE mcp_section_jobs SET status = ? WHERE id = ?", (status, rid))
        elif status == "completed":
            return True
        else:
            finish(rid, status, result["error"] or "Задание MCP не завершилось")
    return False


def mcp_recover_records(db, queue, finish):
    for rid, remote in db.execute("SELECT id, remote_id FROM mcp_section_jobs WHERE status = 'saving'").fetchall():
        if remote == queue:
            finish(rid, "failed", "Не удалось запустить часть озвучки MCP")
        elif remote is None:
            finish(rid, "failed", "Сохранение результата прервано перезапуском Studio")


def mcp_active_records(db, cursor, limit):
    rows = db.execute("SELECT * FROM mcp_section_jobs WHERE remote_id IS NOT NULL"
                      " AND user_id IN (SELECT id FROM users WHERE disabled=0) AND (created, id) > (?, ?)"
                      " ORDER BY created, id LIMIT ?", (*cursor, limit)).fetchall()
    return rows, (rows[-1]["created"], rows[-1]["id"]) if rows and len(rows) == limit else None


def mcp_record_page(db, uid, section, before, without_clips, options):
    video, photo, limit = options
    cursor = db.execute("SELECT created, rowid FROM mcp_section_jobs WHERE user_id = ? AND section = ? AND id = ?",
                        (uid, section, before)).fetchone() if before else None
    if before and cursor is None:
        return None
    filtered = without_clips and section == "video"
    rows = db.execute(*mcp_history_query(uid, section, cursor, filtered, video, photo, limit)).fetchall()
    page = mcp_history_page(rows, limit)
    if filtered and not before:
        active = db.execute("SELECT * FROM mcp_section_jobs WHERE user_id = ? AND section = 'video'"
                            " AND remote_id IS NOT NULL ORDER BY created DESC, rowid DESC LIMIT 1", (uid,)).fetchone()
        page["active"] = history_view(active, True) if active is not None else None
    return page


def mcp_retry_record(db, rid, uid, saved, file, mid):
    if mid is None:
        mcp_retry_update(saved, file, None)
        db.execute("UPDATE mcp_section_jobs SET result = ? WHERE id = ?", (json_encode(saved, ensure_ascii=False), rid))
        return 0
    db.execute(_LINK, (rid, uid, mid))
    size = db.execute("SELECT size FROM media WHERE id = ?", (mid,)).fetchone()[0]
    mcp_retry_update(saved, file, mid)
    db.execute("UPDATE mcp_section_jobs SET result = ?, status = 'completed' WHERE id = ?",
               (json_encode(saved, ensure_ascii=False), rid))
    return size


def mcp_close_retry(db, rid, saved):
    error = mcp_retry_finish(saved)
    db.execute("UPDATE mcp_section_jobs SET result = ?, error = ? WHERE id = ?",
               (json_encode(saved, ensure_ascii=False), error, rid))


def mcp_delete_record(db, uid, section, rid):
    mids = [row[0] for row in db.execute("SELECT media_id FROM mcp_section_files WHERE job_id = ?", (rid,))]
    for query in mcp_history_delete(uid, section, rid):
        db.execute(*query)
    return mids


def mcp_remove_gallery_file(db, row, source, mask, share):
    queries, lookup = mcp_gallery_delete(row, source, mask, share)
    for query in queries:
        db.execute(*query)
    remaining = db.execute(*lookup).fetchone()
    if update := mcp_gallery_update(remaining, row["mcp_job_id"], row["media_id"]):
        db.execute(*update)
    return {row["media_id"], source, mask} - {None}
