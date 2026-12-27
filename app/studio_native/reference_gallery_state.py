"""Параметры страниц ленты и переходы состояний заданий фото и видео."""
from .reference_chains import video_step
from .reference_photo import photo_text


def gallery_filters(model, after, after_id):
    if (after is None) != (after_id is None):
        raise ValueError("after и after_id — только вместе")
    extra = " AND model = ?" if model else ""
    return " AND deleted IS NULL" + extra, extra, (model,) if model else (), None if after is None else (after, after_id)


def gallery_mcp_query(uid, ident, video, status):
    field = "f.media_id" if video else "m.id"
    if status:
        return (f" AND j.user_id = ? AND (COALESCE({field}, j.id) = ? OR j.id = ?) ORDER BY {field} LIMIT 1",
                (uid, ident, ident))
    return f" AND j.user_id = ? AND COALESCE({field}, j.id) = ?", (uid, ident)


def photo_bind_series(jobs, task):
    for job in jobs:
        job.series = jobs if len(jobs) > 1 else None
        job.task = task


def photo_end_queued(job, state, detail, now):
    job.state, job.detail, job.finished_at = state, detail, now
    job.image = job.mask = None
    job.prompt = ""


def photo_cancel(job, cancelling, now):
    if job.state == "working":
        job.state, job.detail = "cancelling", cancelling
        return "cancelling"
    if job.state == "queued":
        photo_end_queued(job, "cancelled", "отменено", now())
        return "cancelled"


def photo_tasks(jobs, user_id=None):
    return {j.task for j in jobs if (user_id is None or j.user_id == user_id) and j.task and not j.task.done()}


def photo_accept_text(job, body, words):
    text, job.truncated = photo_text(body)
    if not text:
        return "no_description", words[job.kind][2]
    if job.truncated and job.kind == "translation":
        return "length", "перевод не уместился в ответ модели — сократите промпт"
    job.description = text


def photo_deliver(job, now):
    if job.description is None:
        return None
    if job.delivered_at is None:
        job.delivered_at = now()
    return {"state": "done", "text": job.description, "truncated": job.truncated}


def photo_release_ocr(options, results, labels):
    model = next(iter(options), None)
    if model is not None:
        name = "ocr: " + model if model in results else model
        labels[name] = options[model].get("label") or model
        return name


def photo_release_wait(job, kinds, success, done_wait, cancel_wait):
    if job.kind in kinds and job.description_started:
        cancelled = job.state == "cancelling"
        return cancelled, done_wait if success and not cancelled else cancel_wait


def video_sources(rows):
    return list({r["source_media_id"] for r in rows if r["chain"] is None and r["source_media_id"] is not None})


def video_ancestors(rows):
    return {r["media_id"]: r for r in rows}


def video_mcp_chain(out, annotated):
    step = video_step(video_id=out["id"], prompt=out["prompt"], prompt_source=out["prompt_source"],
                      seconds=out["seconds"], quality=out["quality"], created=out["created"])
    if out["media_id"]:
        step["media_id"] = out["media_id"]
    out["chain"] = annotated + [step]


def video_repeat_source(reply):
    saved = reply["history"]
    return saved["id"], ((saved["result"] or {}).get("video") or {}).get("source_media_id")


def video_repeat_items(rows, render, message):
    return {"items": [render(r) for r in rows if r is not None], "message": message}
