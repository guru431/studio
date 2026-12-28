"""Объединение заданий и чтение очередей."""
from .reference_activity_queries import active_accounts
from .reference_job_activity import activity_answers, activity_users
from .reference_job_board import job_selection, speech_headers, speech_panels
from .reference_job_panels import chat_panels
from .reference_jobs import gallery_jobs, speech_jobs
from .reference_panel import media_job
from .reference_record_pages import activity_gallery, activity_replies


def board_accounts(db, running, gallery, cutoff, sources, media, active):
    users = db.execute(*active_accounts(running, gallery, cutoff))
    return activity_users(users, *sources, media, active)


def board_history_rows(db, source, uid, running, terminal, hidden, page):
    active, done = job_selection(*source, uid, running, terminal, hidden, page)
    return db.execute(*active).fetchall(), db.execute(*done).fetchall()


def board_speech(db, uid, going, done, length, since, callbacks):
    groups = speech_jobs(going, done)
    query = speech_headers(uid, groups, length, since)
    headers = db.execute(*query) if query else ()
    return speech_panels(groups, headers, *callbacks, length)


def board_gallery(db, uid, after, photos, videos, active, cancel):
    items = []
    for section, query, title in (("photo", photos, "Картинка"), ("video", videos, "Ролик")):
        rows = db.execute(activity_gallery(query), (uid, after))
        items.extend(gallery_jobs(rows, section, title, active, cancel[section]))
    return items


def board_answers(db, uid, after, answers, streams, card):
    mine = activity_answers(answers, uid, after)
    if not mine:
        return []
    return chat_panels(db.execute(*activity_replies(uid, mine)).fetchall(), streams, mine, card)


def board_workbench_job(folder, uid, read, status):
    job = read(folder / "job.json", {})
    if "owner" not in job or (uid is not None and job["owner"] != uid) or (folder / "purge").exists():
        return None
    info = status(folder)
    if info.get("state") in ("queued", "running", "done", "cancelled", "failed"):
        return folder, job, info


def board_media(rows, after, terminal, states, ttl, ident, queues):
    result = []
    queued = running = 0
    for folder, job, info in rows:
        queued += info["state"] == "queued"
        running += info["state"] == "running"
        finished_at = info.get("finished")
        if info["state"] in terminal:
            if finished_at is None:
                try:
                    finished_at = (folder / "status.json").stat().st_mtime
                except FileNotFoundError:
                    continue
            if finished_at < after:
                continue
        if not ident or folder.name == ident:
            result.append(media_job(folder.name, job, info, finished_at, states, ttl))
    if queues is not None:
        queues["media"] = {"queued": queued, "running": running}
    return result
