"""Очереди распознавания и озвучки. Ввод-вывод и отмена задач принадлежат циклу событий."""
from .reference_agent_json import json_encode
from .reference_narration import speech_outcome


def audio_queue_ahead(row, speech_key):
    table, field = ("speeches", speech_key) if speech_key else ("transcripts", "created")
    key = row["queued"] if speech_key and row["queued"] is not None else row["created"]
    return (f"SELECT COUNT(*) FROM {table} WHERE user_id = ? AND state = 'queued'"
            f" AND ({field} < ? OR ({field} = ? AND id < ?))",
            (row["user_id"], key, key, row["id"]))


def audio_queue_drop(speech, uid, ident, chat):
    table = "speeches" if speech else "transcripts"
    where, args = "", (uid,)
    if ident:
        where, args = " AND id = ?", (uid, ident)
    elif speech and chat:
        where, args = " AND chat_id = ?", (uid, chat)
    return f"SELECT id FROM {table} WHERE user_id = ? AND state = 'queued'" + where, args


def audio_resume(rows, epochs, snapshot):
    for row in rows:
        epochs[row["id"]] = snapshot(row["user_id"])
    return {row["user_id"] for row in rows}


def audio_active_jobs(jobs, uid, rows):
    items = jobs.values() if rows is None else [jobs[r["id"]] for r in rows if r["id"] in jobs]
    return [j for j in items if (uid is None or j.user_id == uid) and j.task is not None and not j.task.done()]


def audio_stop_plan(jobs, requested):
    cancel, wait = [], []
    for job in jobs:
        if not job.by_user:
            if requested:
                job.by_user = True
            cancel.append(job.task)
        wait.append(job.task)
    return cancel, wait


def audio_unstarted(jobs, job, interrupted):
    if jobs.get(job.id) is job:
        return ("cancelled", "отменено") if job.by_user else ("error", interrupted)


def audio_wait(job, since, now, timeout, label):
    since = now if since is None else since
    if now - since >= timeout:
        return None
    job.stage = f"жду карту · {label}" if label is not None else "жду карту"
    job.stage_at = since
    return since


def audio_initial(row, uid, conn, source, started, minutes, dubbing):
    job = dict(id=row["id"], user_id=uid, conn=conn, model=row["model"], language=row["language"], mcp_source=source)
    if minutes is None:
        job.update(voice=row["voice"], text=row["text"])
    else:
        job.update(source_media_id=row["source_media_id"], listen_media_id=row["listen_media_id"], stage_at=started,
                   minutes_kind=minutes.pop(row["id"], ""), dubbing=dubbing.pop(row["id"], None))
    return job


def audio_finish(ident, status, detail, now, extra, previous, note):
    if note is not None:
        cols, dropped = speech_outcome(previous, status, detail, now, extra, note)
        table = "speeches"
    else:
        cols, dropped = dict(state=status, detail=detail, finished=now, **extra), None
        table = "transcripts"
    sets = ", ".join(f"{key} = ?" for key in cols)
    return f"UPDATE {table} SET {sets} WHERE id = ? AND finished IS NULL", [*cols.values(), ident], dropped


def speech_insert(plan, uid, conn, model, voice, name, language, queued, source):
    src = json_encode(source) if source else None
    rows = [[sid, uid, conn.id if conn else None, model, voice, name, piece, queued, at, at,
             chat_id, created, language, src] for sid, piece, at, chat_id, created in plan]
    return ("INSERT INTO speeches(id, user_id, connection_id, model, voice, voice_name, text, state, detail,"
            " created, queued, chat_id, chat_created, language, mcp_source)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)", rows)


def transcript_insert(tid, uid, conn, model, name, source, queued, now, language, listen, mcp):
    return ("INSERT INTO transcripts(id, user_id, connection_id, model, name, source_media_id, state, detail,"
            " created, language, listen_media_id, mcp_source) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
            (tid, uid, conn.id if conn else None, model, name, source, queued, now, language, listen,
             json_encode(mcp) if mcp else None))


def transcript_retry(tid, uid, conn, model, language, mcp, queued, now):
    return ("UPDATE transcripts SET connection_id = ?, model = ?, language = ?, mcp_source = ?, state = 'queued',"
            " detail = ?, created = ?, finished = NULL, duration = NULL WHERE id = ? AND user_id = ?",
            (conn.id if conn else None, model, language, json_encode(mcp) if mcp else None, queued, now, tid, uid))


def transcript_completed(job, result, new_copy, speakers, text):
    files = [(job.id, job.user_id, mid) for mid in job.files]
    return files, ("done", "готово", {"result_media_id": result, "listen_media_id": job.listen_media_id or new_copy,
                                      "speakers": speakers, "text": text})


def transcript_media(row, extras):
    files = {row["source_media_id"], row["result_media_id"], row["listen_media_id"]} | {r["media_id"] for r in extras}
    return files - {None, ""}
