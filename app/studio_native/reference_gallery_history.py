"""История генерации изображений и видео и единая выдача с удалёнными результатами."""
from .reference_chains import video_counts
from .reference_gallery import video_view
from .reference_gallery_flow import gallery_purge_ids, photo_batch, photo_history, video_checkpoint, video_watch
from .reference_gallery_records import gallery_ancestors, photo_recovery, video_completion
from .reference_gallery_replay import (
    photo_feed, photo_list_entry, photo_restart_job, photo_restart_target, video_feed, video_partial,
)
from .reference_gallery_state import video_ancestors, video_repeat_items, video_sources
from .reference_gallery_tasks import video_poll
from .reference_history_queries import history_cursor


def photo_store(db, job, text_kinds, restarting):
    record = photo_history(job, text_kinds, restarting)
    if record is None:
        return False
    sql, args, notify = record
    return bool(db.execute(sql, args).rowcount and notify)


def photo_recover(db, now, seconds, interrupted, restarting, resumed):
    stop, retry = photo_recovery(now, seconds, interrupted, restarting, resumed)
    return db.execute(*stop).rowcount, db.execute(*retry).rowcount


def photo_restore_queue(db, jobs, labels, targets, checks, factory, now):
    resumed, changed = labels
    route, mask_allowed, error = checks
    queues = {}
    rows = db.execute("SELECT * FROM images WHERE state = 'queued' AND detail = ?"
                      " ORDER BY user_id, created DESC, id", (resumed,)).fetchall()
    for row in rows:
        try:
            target = photo_restart_target(row, *targets)
        except (error, ValueError, IndexError, TypeError):
            target = None
        fields = photo_restart_job(row, target, route, mask_allowed, resumed)
        if fields is None:
            db.execute("UPDATE images SET state = 'error', detail = ?, finished = ? WHERE id = ?",
                       (changed, now(), row["id"]))
            continue
        job = factory(**fields)
        jobs[job.id] = job
        queues.setdefault(job.user_id, []).append(job)
    return queues


def photo_make_series(body, common, series, before, options, callbacks, now):
    count, seeds, strengths = series
    label, seed_supported = options
    new_id, factory, insert = callbacks
    ids = [new_id().hex for _ in range(count)]
    jobs = photo_batch(factory, ids, seeds, strengths, now, body, common)
    for job, strength in zip(jobs, strengths):
        insert(job, before, strength, label, seed_supported)
    return ids, jobs


def photo_history_entry(row, jobs, with_chain, now, chain_of, annotate):
    end = row["finished"] if row["finished"] is not None else now()
    chain = chain_of(row["user_id"], row)
    out = photo_list_entry(row, chain, jobs, end)
    if with_chain:
        out["chain"] = annotate(row["user_id"], chain)
    return out


def video_history_entry(row, with_chain, steps, active, now, chain_of, annotate):
    end = row["finished"] if row["finished"] is not None else now()
    chain = chain_of(row["user_id"], row) if with_chain else None
    out = video_view(row, len(chain) if with_chain else steps, end, active)
    if with_chain:
        out["chain"] = annotate(row["user_id"], chain)
    return out


def gallery_listing(db, uid, source, cursor, filters, render, videos):
    before, before_id, limit = cursor
    extra, remote_extra, args, newer = filters

    def page(table, suffix):
        return db.execute(*history_cursor((table, "*", suffix), uid, args, before, before_id, newer, limit))

    if videos is None:
        return photo_feed(page("images", extra), page("(" + source + ")", remote_extra), limit, newer is not None, render)
    counts, remote = videos
    rows = page("videos", extra).fetchall()
    external = page("(" + source + ")", remote_extra)
    return video_feed(rows, external, counts(uid, rows), limit, newer is not None, render, remote)


def video_history_counts(db, uid, rows, depth, lookup):
    sources = video_sources(rows)
    parents = video_ancestors(db.execute(*gallery_ancestors(uid, sources, depth))) if sources else {}
    return video_counts(rows, parents, lookup, depth)


def video_settle(db, vid, status, detail, mid, now, active):
    query = video_partial(vid, status, active)
    partial = db.execute(*query).fetchone() if query else None
    return db.execute(*video_completion(vid, status, detail, mid, partial, now(), active)).rowcount == 1


def video_prefix(db, row, combined, segment, sending, active, owned):
    assembled, seconds, seed = segment
    if not db.execute(*video_checkpoint(row, combined, assembled, seconds, seed, sending, active)).rowcount:
        return False
    owned.remove(combined)
    if row["media_id"]:
        owned.add(row["media_id"])
    return True


def video_repeated(db, uid, made, render, message):
    rows = [db.execute("SELECT * FROM videos WHERE id = ? AND user_id = ?", (vid, uid)).fetchone() for vid in made]
    return video_repeat_items(rows, render, message)


def video_poll_groups(db, boot, now, stale, clause, watches, limit):
    paused, watching, turns = watches
    rows = db.execute(*video_watch(boot, now, stale, clause)).fetchall()
    return video_poll(rows, paused, watching, limit, turns, now)


def gallery_purge(db, uid, ident, image):
    table = "images" if image else "videos"
    row = db.execute(f"SELECT * FROM {table} WHERE id = ? AND user_id = ?", (ident, uid)).fetchone()
    if row is not None:
        db.execute(f"DELETE FROM {table} WHERE id = ? AND user_id = ?", (ident, uid))
        return gallery_purge_ids(row, image)


def card_videos(db, lookup, error):
    jobs = []
    for row in db.execute("SELECT id, user_id, connection_id, model, state, created FROM videos"
                          " WHERE state IN ('queued', 'in_progress')").fetchall():
        try:
            conn = lookup(row["user_id"], row["connection_id"], gate=False)
        except error:
            continue
        jobs.append((row, conn))
    return jobs
