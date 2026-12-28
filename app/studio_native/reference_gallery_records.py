"""Восстановление заданий галереи, запись шагов и выборка предков."""
from .reference_agent_json import json_encode
from .reference_chains import video_step
from .reference_gallery_tasks import photo_step
from .reference_media_gateway import video_initial
from .reference_photo import photo_expired


def gallery_ancestors(uid, sources, depth):
    marks = ",".join("?" for _ in sources)
    return (
        "WITH RECURSIVE ancestors(id, media_id, source_media_id, steps, depth) AS ("
        " SELECT id, media_id, source_media_id, json_array_length(chain), 1 FROM images"
        f" WHERE user_id = ? AND media_id IN ({marks})"
        " UNION SELECT i.id, i.media_id, i.source_media_id, json_array_length(i.chain), a.depth + 1"
        " FROM images i JOIN ancestors a ON i.media_id = a.source_media_id"
        " WHERE i.user_id = ? AND a.steps IS NULL AND a.depth < ?)"
        " SELECT id, media_id, source_media_id, steps FROM ancestors",
        [uid, *sources, uid, depth])


def photo_recovery(now, seconds, interrupted, restarting, resumed):
    return (
        ("UPDATE images SET state = 'error', detail = ?, finished = COALESCE(finished, ?)"
         " WHERE (state IN ('working', 'cancelling', 'queued') OR (state = 'error' AND detail = ?))"
         " AND (state = 'cancelling' OR detail = ? OR deleted IS NOT NULL OR (state = 'error' AND finished < ?)"
         " OR (state IN ('working', 'queued') AND created < ?)"
         " OR user_id NOT IN (SELECT id FROM users WHERE disabled = 0))",
         (interrupted, now, restarting, resumed, now - seconds, now - seconds)),
        ("UPDATE images SET state = 'queued', detail = ?, finished = NULL"
         " WHERE state IN ('working', 'queued') OR (state = 'error' AND detail = ?)",
         (resumed, restarting)))


def photo_record(job, before, strength, label, seed_supported, route):
    chain = before + [photo_step(job, strength, label, seed_supported)]
    return ("INSERT INTO images(id, user_id, kind, model, prompt, size, seed, strength, source_media_id,"
            " mask_media_id, state, detail, created, chain, route) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [job.id, job.user_id, job.kind, job.model, job.prompt, job.size, job.seed, strength,
             job.source_media_id, job.mask_media_id, job.state, job.detail, job.started,
             json_encode(chain, ensure_ascii=False), route])


def photo_prune(jobs, now, keep, text_keep):
    expired, delivered = photo_expired(jobs.values(), now, keep, text_keep)
    for job_id in expired:
        jobs.pop(job_id, None)
    for job in delivered:
        job.description = None


def photo_acknowledge(job, uid, kind):
    if job is not None and job.user_id == uid and job.kind == kind and job.state == "done":
        job.description = None


def photo_forget(jobs, uid, cancel):
    for job in jobs:
        if job.user_id == uid:
            job.description = None
            cancel(job)


def video_record(answer, active, seed, before, video_id, uid, conn_id, gateway_id, source_id, prompt, body, started):
    status, progress, detail, prompt_source, used_seed = video_initial(answer, active, seed)
    chain = before + [video_step(
        video_id=video_id, prompt=prompt, prompt_source=prompt_source, seconds=body.sequence_seconds or body.seconds,
        quality=body.quality, created=started)]
    return ("INSERT INTO videos(id, user_id, connection_id, gateway_id, source_media_id, prompt, prompt_source,"
            " seconds, quality, smooth, seed, state, progress, detail, created, chain, model, sequence_seconds)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [video_id, uid, conn_id, gateway_id, source_id, prompt, prompt_source, body.seconds, body.quality,
             int(body.smooth), used_seed, status, progress, detail, started,
             json_encode(chain, ensure_ascii=False), body.model, body.sequence_seconds])


def video_completion(video_id, status, detail, media_id, partial, now, where_active):
    if partial:
        status, detail, media_id = "done", "Сохранена готовая часть ролика", partial[0]
    progress = ", progress = 100, seconds = coalesce(nullif(assembled_seconds,0), seconds)" if status == "done" else ""
    return (f"UPDATE videos SET state = ?, detail = ?, media_id = ?, finished = ?{progress}"
            f" WHERE id = ? AND {where_active}", (status, detail, media_id, now, video_id))
