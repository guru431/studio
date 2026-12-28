"""Запись документа, правки страниц, восстановление и остановка очередей."""
from .reference_agent_json import json_decode
from .reference_document_jobs import scan_page_change, scan_users
from .reference_document_queries import scan_retry_query, scan_retry_updates
from .reference_document_records import (
    document_outcome, document_restart, scan_attachment_update, scan_insert, scan_layer_finish,
)
from .reference_scan_jobs import scan_repeat, scan_text
from .reference_scan_lifecycle import document_cancel, scan_excerpt, scan_terminal


def scan_create(db, identity, engine, document, pages):
    record, entries = scan_insert(identity, engine, document, pages)
    db.execute(*record)
    db.executemany(*entries)


def scan_private(db, sid, attachment, routed):
    row = db.execute("SELECT attachment_id FROM scans WHERE id = ?", (sid,)).fetchone()
    if row is not None and row["attachment_id"] is not None and attachment(row["attachment_id"]):
        return True
    translations = db.execute("SELECT cleaner_used, user_id, connection_id FROM translations WHERE scan_id = ?",
                              (sid,)).fetchall()
    return any(r["cleaner_used"] or routed(r["user_id"], r["connection_id"]) for r in translations)


def scan_retry_input(db, uid, sid, page, terminal, error):
    row = db.execute("SELECT state, connection_id, attachment_id, mcp_source FROM scans WHERE id = ? AND user_id = ?"
                     " AND deleted IS NULL", (sid, uid)).fetchone()
    scan_terminal(row, terminal, error)
    pages = db.execute(*scan_retry_query(sid, page)).fetchall()
    if not pages:
        raise error(409, {"code": "nothing", "message": "распознавать заново нечего"})
    return row, pages


def scan_requeue(db, sid, pages, row, queued):
    for query in scan_retry_updates(sid, pages, row, queued):
        db.execute(*query)


def scan_repeat_input(db, uid, sid, terminal, error):
    row = db.execute("SELECT name, state, source_media_id FROM scans WHERE id = ? AND user_id = ?"
                     " AND deleted IS NULL", (sid, uid)).fetchone()
    scan_terminal(row, terminal, error)
    pages = scan_repeat(db.execute("SELECT n, state, media_id, coalesce(recognized, text) AS text FROM scan_pages"
                                   " WHERE scan_id = ? ORDER BY n", (sid,)))
    return row, pages


def scan_history_text(db, sid):
    return scan_text(db.execute("SELECT text FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer')"
                                " ORDER BY n", (sid,)))


def scan_attachment_text(db, sid, marks, limit):
    rows = db.execute("SELECT n, state, text, detail FROM scan_pages WHERE scan_id = ? ORDER BY n", (sid,))
    return scan_excerpt(rows, marks, limit)


def scan_complete(db, sid, outcome, served, now, handlers, limit):
    status, detail, text = outcome
    failed, notify, marker = handlers
    prior = db.execute("SELECT layer_prior FROM scans WHERE id = ? AND finished IS NULL", (sid,)).fetchone()
    if query := scan_layer_finish(prior, sid):
        db.execute(*query)
        if status == "error":
            failed[sid] = detail
        return
    if text is None:
        text = scan_history_text(db, sid) or None
    if not db.execute(*document_outcome(sid, status, detail, now(), text, False)).rowcount:
        return
    if db.execute(f"SELECT 1 FROM scans WHERE id = ? AND {served}", (sid,)).fetchone() is None:
        notify("scans", sid)
    row = db.execute("SELECT attachment_id FROM scans WHERE id = ?", (sid,)).fetchone()
    if row is not None and row["attachment_id"] is not None:
        value = scan_attachment_text(db, sid, True, limit) if status == "done" else marker(detail)
        db.execute(*scan_attachment_update(row["attachment_id"], value, False))


def scan_edit_page(db, row, n, text, labels, limit):
    sid = row["id"]
    restore = text is None
    if restore:
        text = db.execute("SELECT recognized FROM scan_pages WHERE scan_id = ? AND n = ?", (sid, n)).fetchone()[0]
    if query := scan_page_change(sid, n, text, restore, *labels):
        db.execute(*query)
    db.execute("UPDATE scans SET text = ? WHERE id = ?", (scan_history_text(db, sid) or None, sid))
    if row["attachment_id"] is not None and row["state"] == "done":
        value = scan_attachment_text(db, sid, True, limit)
        db.execute(*scan_attachment_update(row["attachment_id"], value, True))


def scan_recover(db, lease_key, lease_lost, finish, interrupted):
    kept = db.execute("SELECT value FROM settings WHERE key = ?", (lease_key,)).fetchone()
    db.execute("DELETE FROM settings WHERE key = ?", (lease_key,))
    for uid, cid in json_decode(kept[0]) if kept is not None else []:
        lease_lost(uid, cid)
    rows = db.execute(document_restart(False)[0]).fetchall()
    for row in rows:
        finish(row["id"], "error", interrupted)
        if row["state"] != "queued":
            lease_lost(row["user_id"], row["connection_id"])
    return len(rows)


def scan_restore_queue(db, jobs, handlers, finish, labels, error):
    resolve, job_type, now, snapshot = handlers
    cancelled, missing = labels
    rows = db.execute(document_restart(False)[1]).fetchall()
    for row in rows:
        sid, uid = row["id"], row["user_id"]
        if row["disabled"] or row["deleted"] is not None:
            finish(sid, "cancelled", cancelled)
            continue
        try:
            conn, source = resolve(uid, row, gate=False)
        except error:
            finish(sid, "error", missing)
            continue
        jobs[sid] = job_type(id=sid, user_id=uid, conn=conn, mcp_source=source, stage_at=now(), epoch=snapshot(uid))
    return scan_users(rows, jobs)


def document_stop_waiting(db, uid, translation, jobs, finish, cancelled):
    table = "translations" if translation else "scans"
    rows = db.execute(f"SELECT id FROM {table} WHERE user_id = ? AND state = 'queued'", (uid,)).fetchall()
    for row in rows:
        finish(row["id"], "cancelled", cancelled)
        jobs.pop(row["id"], None)


def document_interrupt(db, ident, job, state, message, translation):
    if query := document_cancel(ident, job, state, message, translation):
        db.execute(*query)
        if translation and job.request is not None:
            job.request.cancel()
        return "cancelling"
    return state
