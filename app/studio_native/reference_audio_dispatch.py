"""Общий выбор и запуск расшифровок и озвучек."""
from .reference_agent_json import json_decode
from .reference_speech import speech_phrases


class AudioDispatch:
    def __init__(self, columns, speech_key):
        self.table = "speeches" if speech_key else "transcripts"
        self.columns = columns
        self.speech_key = speech_key

    def row(self, uid, ident):
        return (f"SELECT {self.columns} FROM {self.table} WHERE id = ? AND user_id = ? AND deleted IS NULL",
                (ident, uid))

    def eligible(self):
        return (f"SELECT id,user_id FROM {self.table} WHERE state='queued' AND deleted IS NULL"
                " AND user_id IN (SELECT id FROM users WHERE disabled=0)")

    def count(self, uid, chat):
        if self.speech_key:
            return ("SELECT COUNT(DISTINCT chat_id) FROM speeches WHERE user_id = ?"
                    " AND state IN ('queued', 'working') AND chat_id IS NOT ?", (uid, chat))
        return "SELECT COUNT(*) FROM transcripts WHERE user_id = ? AND state = 'queued'", (uid,)

    def pending(self, uid, first):
        columns = self.columns if first else "id"
        sort = self.speech_key or "created"
        limit = " LIMIT 1" if first else ""
        return (f"SELECT {columns} FROM {self.table} WHERE user_id = ? AND state = 'queued'"
                f" ORDER BY {sort}, id{limit}", (uid,))

    def claim(self, row, epochs, uid, snapshot):
        epoch = epochs.pop(row["id"], None) or snapshot(uid)
        label = "готовлю" if self.speech_key else "готовлю запись"
        return (epoch, f"UPDATE {self.table} SET state = 'working', detail = '{label}'"
                " WHERE id = ? AND state = 'queued'", (row["id"],))

    def stage(self, job, label=None, now=None):
        if label is not None:
            job.stage = label
        if now is not None:
            job.stage_at = now
        return f"UPDATE {self.table} SET detail = ? WHERE id = ? AND state = 'working'", (job.stage, job.id)


def audio_source(row, uid, get, refusal):
    source = json_decode(row["mcp_source"]) if row["mcp_source"] else None
    conn = None
    if source is None:
        try:
            conn = get(uid, row["connection_id"], gate=False)
        except refusal:
            pass
    return conn, source


def audio_running(job):
    return job is not None and job.task is not None and not job.task.done()


def audio_failure(error, kind):
    if kind == "expected":
        detail = str(error)
    elif kind == "http":
        detail = error.detail.get("message", "сбой службы") if isinstance(error.detail, dict) else "сбой службы"
    else:
        detail = f"сбой службы: {type(error).__name__}"
    return "error", detail, {}


def speech_plan(job, presets, phrase_limit, external_limit, preset_limit):
    local = job.conn.kind == "srvllm"
    limit = preset_limit if presets else phrase_limit if local else external_limit
    return local, speech_phrases(job.text, limit)


def speech_piece(job, number, total):
    job.stage = f"озвучиваю {number} из {total}"
    return job.stage


def speech_current_part(job, index):
    return job.files[index] if job is not None and 0 <= index < job.ready else None


def speech_blocked(rows, terminal):
    return any(r["state"] not in terminal and r["state"] != "queued" for r in rows)


def speech_edit_error(row, chat_id, terminal):
    if row["state"] not in terminal:
        return 409, {"code": "running", "message": "дождитесь озвучки или отмените её"}
    if chat_id is not None and chat_id != row["chat_id"]:
        return 422, {"code": "chat", "message": "нельзя перенести запись в другой чат"}


def speech_pending(row, sid):
    chat = row["chat_id"] or sid
    query = None
    if row["chat_id"]:
        query = ("SELECT 1 FROM speeches WHERE user_id = ? AND chat_id = ? AND id != ?"
                 " AND state IN ('queued', 'working')", (row["user_id"], chat, sid))
    return chat, query


def speech_read_route(answer, row):
    return (row["connection_id"] if row is not None else None), bool(answer is not None and answer["cleaner_request"])


def speech_translation_query(uid, origin):
    return ("SELECT connection_id, cleaner_used, EXISTS (SELECT 1 FROM cleaner_contexts c"
            " WHERE c.resource = 'translate' AND c.item_id = t.id AND c.user_id = t.user_id) AS has_context"
            " FROM translations t WHERE id = ? AND user_id = ?", (origin, uid))


def transcript_prepare(job, duration, step, source, tmp, whole):
    single = duration <= step
    compressed = source if job.listen_media_id else (tmp if single else whole)
    if job.dubbing and job.dubbing["mode"] == "vot":
        return compressed, single, "original_voice"
    return compressed, single, None if job.listen_media_id else "compress"


def transcript_display(row, jobs, detail, waiting):
    job = jobs.get(row["id"])
    return (detail(job) if job is not None and row["state"] == "working"
            else waiting(row) if row["state"] == "queued" else row["detail"])


def transcript_retry_selection(row, fields):
    if row["mcp_source"] and not fields.intersection({"mcp", "connection_id", "model"}):
        return True, json_decode(row["mcp_source"])
    return False, None


def transcript_legacy_query(rid):
    return ("SELECT j.* FROM mcp_section_jobs j WHERE j.section = 'transcribe' AND j.remote_id IS NULL"
            " AND j.status <> 'saving' AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id)"
            + (" AND j.id = ?" if rid is not None else ""), (rid,) if rid is not None else ())


def transcript_file_query(row, legacy):
    if legacy:
        return ("SELECT m.id, m.mime, m.download_name FROM mcp_section_files f JOIN media m"
                " ON m.id = f.media_id AND m.user_id = f.user_id"
                " WHERE f.job_id = ? AND f.user_id = ? ORDER BY f.rowid", (row["id"], row["user_id"]))
    return ("SELECT m.id, m.download_name AS name FROM transcript_files f JOIN media m"
            " ON m.id = f.media_id AND m.user_id = f.user_id"
            " WHERE f.user_id = ? AND f.transcript_id = ? ORDER BY f.rowid", (row["user_id"], row["id"]))


def transcript_text_query(columns, last):
    return (f"SELECT {columns} FROM transcripts WHERE state = 'done' AND result_media_id IS NOT NULL"
            " AND (text IS NULL OR edits IS NOT NULL) AND id > ? ORDER BY id LIMIT 1", (last,))


def transcript_attachment_query(att_id, uid, name, mid, text, now, tid):
    return ("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created,"
            " source_transcript_id) VALUES (?, ?, NULL, 'document', ?, ?, ?, ?, ?, ?)",
            (att_id, uid, name, mid, text, len(text), now, tid))
