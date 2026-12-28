"""Серия фотографий, видимость шагов, возобновление и продвижение видео."""
from .reference_gallery_tasks import photo_variations
from .reference_jobs import video_update
from .reference_media_gateway import video_candidates, video_form, video_initial


def photo_input_error(body, image, mask, brush):
    if image is None:
        if mask is not None or body.mask_media_id is not None:
            return brush, 422
        if body.size == "original":
            return "для исходного размера нужно фото", 422
    if mask is not None and body.mask_media_id is not None:
        return "нужна одна маска: файл или маска прежней правки", 400


def photo_batch(factory, identifiers, seeds, strengths, now, body, common):
    variants = photo_variations(identifiers, seeds, strengths, now, body.strength, common["image"] is not None)
    return [factory(**variant, **common, prompt=body.prompt) for variant in variants]


def photo_history(job, text_kinds, restarting):
    if job.kind in text_kinds:
        return None
    return ("UPDATE images SET state = ?, detail = ?, seed = ?, media_id = ?, finished = ?"
            " WHERE id = ? AND finished IS NULL",
            (job.state, job.detail, job.seed, job.media_id, job.finished_at, job.id),
            job.finished_at is not None and job.detail != restarting)


def photo_variants(uid, source, image_id, count):
    return ("SELECT * FROM images WHERE user_id = ? AND source_media_id = ? AND id != ?"
            " AND state = 'done' AND media_id IS NOT NULL AND deleted IS NULL"
            " ORDER BY created DESC, id DESC LIMIT ?", (uid, source, image_id, count))


def photo_need_input(job):
    return bool(job.resumed and (job.source_media_id or job.mask_media_id) and job.image is None)


def photo_cancelled_media(job):
    job.description = None
    mid, job.media_id = job.media_id, None
    return mid


def photo_done_cancelled(job, cleanup, words):
    job.state, job.detail = "cancelled", (cleanup or "отменено").replace(words[job.kind][0], "отменено")


def photo_release_plan(job, cancelled, words, text_kinds):
    prefix = "отменено" if cancelled else words[job.kind][0]
    if job.conn.kind != "srvllm":
        return prefix, None, False
    return prefix, job.options.get("release_id"), job.kind in text_kinds


def gallery_chain_query(kind, ident, uid):
    sql = {"image": "SELECT 1 FROM images WHERE id = ? AND user_id = ? AND deleted IS NULL",
           "video": "SELECT 1 FROM videos WHERE id = ? AND user_id = ? AND deleted IS NULL",
           "media": "SELECT 1 FROM media WHERE id = ? AND user_id = ?"}
    return sql[kind], (ident, uid)


def gallery_purge_ids(row, image):
    ids = {row["media_id"], row["source_media_id"]}
    if image:
        ids.add(row["mask_media_id"])
    return ids - {None}


def video_submission(body, model, randbelow):
    chosen = body.seed is None
    seed = randbelow(2**32) if chosen else body.seed
    prompt = body.prompt.strip()
    return chosen, seed, prompt, video_form(model, body.seconds, body.quality, body.smooth, seed, prompt)


def video_pick(data, form, since, skew, claimed):
    found = [v for v in video_candidates(data, form, since - skew) if claimed(v["id"]) is None]
    return found[0] if len(found) == 1 else None


def video_repeat_limit(remote, maximum):
    return (maximum + 2) // 3 * 4 + 4096 if remote is not None and not remote["source_media_id"] else 1024


def video_bind(video_id, gateway_id, answer, active, where):
    values = video_initial(answer, active, None)
    return ("UPDATE videos SET gateway_id = ?, state = ?, progress = ?, detail = ?,"
            " prompt_source = COALESCE(?, prompt_source), seed = COALESCE(?, seed)"
            f" WHERE id = ? AND gateway_id IS NULL AND {where}", (gateway_id, *values, video_id))


def video_progress(row, body, active, where):
    return ("UPDATE videos SET state = ?, progress = ?, detail = ?, prompt = ?, prompt_source = ?, seed = ?"
            f" WHERE id = ? AND {where}", video_update(row, body, active))


def video_checkpoint(row, combined, assembled, next_seconds, seed, sending, where):
    return ("UPDATE videos SET media_id=?, assembled_seconds=?, seconds=?, gateway_id=NULL, seed=?,"
            " state='queued', progress=0, detail=?"
            f" WHERE id=? AND gateway_id=? AND {where} AND deleted IS NULL",
            (combined, assembled, next_seconds, seed, sending, row["id"], row["gateway_id"]))


def video_watch(boot, now, stale, where):
    return (f"SELECT * FROM videos WHERE {where} AND (gateway_id IS NOT NULL"
            " OR created < ? OR created < ?) ORDER BY created", (boot, now - stale))


def video_request_state(status, success):
    if status == 404:
        return "forgotten"
    if status in (401, 403):
        return "refused"
    return "accept" if success else "retry"
