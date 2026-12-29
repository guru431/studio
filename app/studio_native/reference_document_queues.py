"""Ведение очередей распознавания и перевода между обращениями к шлюзу."""
from .reference_document_dispatch import document_next_job, document_start_job
from .reference_document_flows import scan_gateway_answer, scan_gateway_mode, translation_photo_parts
from .reference_document_jobs import scan_model, scan_payload
from .reference_scan_history import document_interrupt, scan_retry_input
from .reference_translation_delivery import translation_destination, translation_free_recent
from .reference_translation_jobs import translation_rows
from .reference_translation_updates import translation_target_language


def scan_gateway_request(conn, png, prompt, model, defaults, limits, actions, error):
    links, api_id, render = actions
    timeouts, tokens = limits
    markdown, timeout = scan_gateway_mode(prompt, conn.s06, defaults, timeouts, error)
    if model is None:
        model = scan_model(links(conn.user_id, "ocr"), conn.id)
        if model is None:
            raise error("выберите модель сканов")
    model = api_id(conn, "ocr", model)
    return markdown, timeout, scan_payload(model, png, prompt, defaults[0], render, tokens, conn.s06)


def scan_gateway_reply(reply, conn, markdown, upstream, words, errors):
    busy, error, failed = errors
    if reply.status_code == 503:
        raise busy(upstream.message(reply) or "карта занята")
    if reply.status_code != 200:
        raise error(upstream.gateway_error(reply, conn))
    return scan_gateway_answer(upstream.json_body(reply), conn.s06, markdown, *words, failed)


def scan_retry_plan(db, uid, sid, page, terminal, lookup, admission, error):
    saved, private, refuse = lookup
    check, queue = admission
    row, pages = scan_retry_input(db, uid, sid, page, terminal, error)
    conn, source = saved(uid, row)
    if conn is not None:
        refuse(conn, private(sid))
    check(uid)
    queue(uid)
    return row, pages, conn, source


def document_take_job(db, uid, lane, jobs, finish, missing):
    while True:
        row = document_next_job(db, uid, lane)
        if row is None:
            return None
        job = jobs.get(row["id"])
        if job is not None:
            return job
        finish(row["id"], "error", missing)


def document_cancel_request(db, ident, row, jobs, finish, messages, translation, error):
    cancelled, cancelling = messages
    if row is None:
        raise error(404, {"code": "gone", "message": "такого документа нет"})
    if row["state"] == "queued":
        finish(ident, "cancelled", cancelled)
        jobs.pop(ident, None)
        scan = row["scan_id"] if translation and row["scan_id"] is not None and not row["has_source"] else None
        return "cancelled", True, scan
    return document_interrupt(db, ident, jobs.get(ident), row["state"], cancelling, translation), False, None


def translation_claim(db, job, jobs, now):
    if jobs.get(job.id) is not job:
        return None
    job.stage, job.stage_at = "готовлю", now()
    row = document_start_job(db, job, True)
    if row is None:
        jobs.pop(job.id)
    return row


def translation_resolve_language(db, job, row, origin, auto):
    lang = translation_destination(row, origin, auto)
    if row["result_lang"] is None:
        translation_target_language(db, lang, job.id)
    return origin, lang


def translation_read_scan(job, sid, actions, limits, messages, error):
    unread, read, save = actions
    maximum, chunk = limits
    why = unread(sid)
    if why is not None:
        raise error(f"{messages[0]}: {why}")
    source = read(sid)
    if len(source) > maximum:
        raise error(messages[1])
    rows = translation_rows(job.id, source, None, chunk)
    save(job, source, rows)
    return len(source), len(rows)


def translation_read_photo(job, content, timing, dimensions, maximum, save, failure):
    if translation_free_recent(job, *timing):
        job.freed = True
    source, rows = translation_photo_parts(job.id, content, dimensions, maximum)
    if source is not None:
        save(job, source, rows)
    elif content.strip():
        raise failure[0](failure[1])
    return len(rows), source is not None


def translation_resume_plan(uid, tid, actions, queue, error):
    check, get, can_continue, saved = actions
    check(uid)
    row = get(uid, tid)
    if not can_continue(row):
        raise error(409, {"code": "nothing", "message": "нечего продолжать — переведите заново"})
    engine = saved(uid, row)
    lane = "text" if row["kind"] == "text" else "file"
    queue(uid, lane)
    return engine, lane
