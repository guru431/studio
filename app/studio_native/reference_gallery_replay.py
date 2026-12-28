"""Восстановление маршрута заданий, сборка ленты и выбор источника."""
from .reference_agent_json import json_decode, json_encode
from .reference_gallery import image_view, mcp_photo_view
from .reference_gallery_state import photo_deliver, photo_end_queued
from .reference_gallery_tasks import gallery_page, photo_recovered


def gallery_feed_sql(tools, photo_result):
    if photo_result is not None:
        return f"""
SELECT COALESCE(m.id, j.id) AS id, j.user_id, j.id AS mcp_job_id, j.server AS mcp_server,
       j.tool, j.status, j.error, j.model, j.prompt, j.created, j.finished, m.id AS media_id, j.server_id,
       json_extract(j.result, '$.photo') AS photo,
       substr(json_extract(j.result, '$.text'), 1, 100) AS report
FROM mcp_section_jobs j
LEFT JOIN mcp_section_files f ON f.job_id = j.id AND f.user_id = j.user_id AND {photo_result}
  AND EXISTS (SELECT 1 FROM media mf WHERE mf.id = f.media_id AND mf.user_id = j.user_id AND mf.mime LIKE 'image/%')
LEFT JOIN media m ON m.id = f.media_id AND m.user_id = j.user_id
WHERE j.section = 'photo' AND j.tool IN {tools}
  AND (m.id IS NOT NULL OR (f.media_id IS NULL AND j.status <> 'completed'))
  AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = COALESCE(m.id, j.id) AND g.user_id = j.user_id)
"""
    return f"""
SELECT COALESCE(f.media_id, j.id) AS id, j.user_id, j.id AS mcp_job_id, j.server_id, j.server, j.tool, j.stamp,
       j.status, j.error, COALESCE(NULLIF(j.model, ''), CASE
           WHEN instr(substr(json_extract(j.result, '$.text'), 1, 256), '. Запрос для Wan:') > 0 THEN 'wan' ELSE '' END
       ) AS model, j.model AS requested_model, j.prompt, j.created, j.finished, f.media_id,
       json_extract(j.result, '$.video') AS video, substr(json_extract(j.result, '$.text'), 1, 256) AS report,
       source.id AS source_media_id
FROM mcp_section_jobs j
LEFT JOIN (
    SELECT f.job_id, f.user_id, f.media_id FROM mcp_section_files f JOIN media m ON m.id = f.media_id
    WHERE m.user_id = f.user_id AND m.mime LIKE 'video/%'
) f ON f.job_id = j.id AND f.user_id = j.user_id
LEFT JOIN media source ON source.id = json_extract(j.result, '$.video.source_media_id') AND source.user_id = j.user_id
WHERE j.section = 'video' AND j.tool IN {tools}
  AND (f.media_id IS NOT NULL OR j.status <> 'completed')
  AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = COALESCE(f.media_id, j.id) AND g.user_id = j.user_id)
"""


def gallery_row(uid, ident, video):
    table = "videos" if video else "images"
    return f"SELECT * FROM {table} WHERE id = ? AND user_id = ? AND deleted IS NULL", (ident, uid)


def photo_gateways(links):
    return [link.connection for link in links if link.connection.kind == "srvllm" and link.connection.proxied]


def photo_route(endpoint, alias, mode):
    return json_encode([*endpoint, alias, mode])


def photo_restart_target(row, chain, gateways, upscale_mode, resolve):
    if not row["route"]:
        return None
    saved_id = json_decode(row["route"])[0]
    uid, model = row["user_id"], row["model"]
    step = chain(uid, row)[-1]
    if step["kind"] == "upscale":
        for conn in gateways(uid):
            if conn.id == saved_id and upscale_mode(conn, model):
                return conn, model, step.get("scale", 2)
        return None
    conn, model = resolve(uid, "photo", saved_id, model)
    return conn, model, None


def photo_restart_job(row, target, route, mask_allowed, detail):
    if target is None:
        return None
    conn, model, scale = target
    if (conn is None or route(conn, model) != row["route"]
            or (row["mask_media_id"] is not None and not mask_allowed(conn, model))):
        return None
    return photo_recovered(row, conn, model, detail, scale)


def photo_shutdown(jobs, interrupted, restarting, now, store):
    for job in jobs:
        if job.state == "queued":
            photo_end_queued(job, "error", interrupted if job.resumed else restarting, now())
            store(job)


def photo_text_view(job, uid, kind, now, words):
    if job is None or job.user_id != uid or job.kind != kind:
        return False, {"code": "gone", "message": "задание забыто или не существовало"}
    if job.state != "done":
        return True, None
    result = photo_deliver(job, now)
    if result is None:
        return False, {"code": "gone", "message": words[kind][1]}
    return True, result


def photo_feed(native, remote, limit, newer, local):
    rows = gallery_page([*native, *remote], limit, newer)
    return {"items": [mcp_photo_view(r) if "mcp_job_id" in r.keys() else local(r, with_chain=False) for r in rows]}


def photo_list_entry(row, chain, jobs, end):
    job = jobs.get(row["id"])
    return image_view(row, chain, job.started if job is not None else row["created"], end)


def video_feed(native, remote, steps, limit, newer, local, external):
    items = [local(row, with_chain=False, steps=steps[row["id"]]) for row in native]
    items.extend(external(row, with_chain=False) for row in remote)
    return {"items": gallery_page(items, limit, newer)}


def video_partial(ident, state, where):
    if state in ("failed", "cancelled"):
        return (f"SELECT media_id FROM videos WHERE id=? AND {where}"
                " AND assembled_seconds>0 AND media_id IS NOT NULL", (ident,))


def video_unreachable(error, timeout, seconds):
    if isinstance(error, timeout):
        return 504, {"code": "timeout", "message": f"шлюз не ответил за {seconds} с"}
    return 502, {"code": "gateway", "message": f"шлюз недоступен: {type(error).__name__}"}


def video_lost(detail, chosen, unfound, manual):
    return {"code": detail["code"], "message": f"{detail['message']} — {unfound if chosen else manual}"}


def video_repeat_note(detail):
    return detail.get("message") if isinstance(detail, dict) else str(detail)
