"""Создание заданий, передача шлюзу, ссылки файлов и учёт места."""
from .reference_broker_session import media_cookie_query
from .reference_gallery_flow import gallery_chain_query, video_bind, video_progress
from .reference_gallery_records import photo_record, video_record
from .reference_media_inventory import media_usage
from .reference_media_stream import media_usage_query


def gallery_start_photo(db, jobs, job, before, settings, route):
    db.execute(*photo_record(job, before, *settings, route))
    jobs[job.id] = job


def gallery_start_video(db, answer, active, seed, before, ids, request):
    db.execute(*video_record(answer, active, seed, before, *ids, *request))


def gallery_active_videos(db, uid, clause):
    return db.execute(f"SELECT * FROM videos WHERE user_id = ? AND {clause}", (uid,)).fetchall()


def gallery_release_video(db, ident, clause):
    db.execute(f"DELETE FROM videos WHERE id = ? AND gateway_id IS NULL AND {clause}", (ident,))


def gallery_bind_video(db, ident, gateway, answer, active, clause):
    return db.execute(*video_bind(ident, gateway, answer, active, clause)).rowcount == 1


def gallery_video_results(db, base, uid, job, render):
    rows = db.execute(base + " AND j.user_id = ? AND j.id = ? ORDER BY f.media_id", (uid, job))
    return [render(row, with_chain=False) for row in rows]


def gallery_update_video(db, row, body, active, clause):
    sql, args = video_progress(row, body, active, clause)
    return db.execute(sql, args).rowcount == 1, args[-2]


def gallery_video_detail(db, ident, detail, clause):
    db.execute(f"UPDATE videos SET detail = ? WHERE id = ? AND {clause}", (detail, ident))


def gallery_chain_live(db, kind, ident, uid):
    return db.execute(*gallery_chain_query(kind, ident, uid)).fetchone() is not None


def media_space_by_type(db, uid, docx, kinds):
    return media_usage(db.execute(*media_usage_query(uid, docx)), kinds)


def media_has_links(db, sql, count, uid, medium):
    return db.execute(sql, (uid, medium) * count).fetchone() is not None


def media_forget_cookies(db, uid):
    db.execute(*media_cookie_query(uid, "remove"))
