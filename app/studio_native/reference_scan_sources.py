"""Эталон выбора источника, восстановления и постановки документов в очередь."""
from .reference_agent_json import json_decode
from .reference_document_batches import document_visible_query, scan_coordinates_query
from .reference_document_flows import document_mcp_model
from .reference_document_queries import (
    scan_occupancy_query, scan_pending_query, scan_progress_query, translation_queue_query,
)
from .reference_document_records import scan_queue_query, scan_layer_start
from .reference_scan_history import scan_repeat_input
from .reference_scan_lifecycle import document_queue_limit, scan_editable, scan_runners_idle, scan_terminal
from .reference_scan_review import scan_external, scan_repeat_files
from .reference_translation_delivery import translation_routes


def document_source(uid, section, selection, connection, model, resolve, pin):
    if selection is None:
        conn, model = resolve(uid, section, connection, model)
        return conn, model, None
    source = pin(uid, section, selection)
    return None, document_mcp_model(source), source


def document_saved_source(uid, row, section, gate, lookup, error, missing):
    get, resolve, check = lookup
    if row["mcp_source"]:
        source = json_decode(row["mcp_source"])
        check(uid, section, source)
        return None, None if section == "ocr" else row["model"], source
    try:
        conn = get(uid, row["connection_id"], gate=gate)
    except error:
        raise error(409, {"code": "no_connection", "message": missing}) from None
    if section == "ocr":
        return conn, None, None
    conn, model = resolve(uid, section, row["connection_id"], row["model"], gate=gate)
    return conn, model, None


def document_visible(db, uid, ident, columns, translation, lock, error):
    def check(sid):
        if lock.RESTRICTED.get() and lock.scan_sections(uid, sid) & lock.RESTRICTED.get():
            raise error(423, {"code": "locked", "message": "Раздел заблокирован"})

    if not translation:
        check(ident)
    row = db.execute(*document_visible_query(uid, ident, columns, translation)).fetchone()
    if row is None:
        raise error(404, {"code": "gone", "message": "такого перевода нет" if translation else "такого документа нет"})
    if translation and row["scan_id"] and row["source_media_id"] is None:
        check(row["scan_id"])
    return row


def scan_page_access(db, row, sid, page, terminal, error):
    if page is not None:
        scan_terminal(row, terminal, error)
        p = db.execute("SELECT state FROM scan_pages WHERE scan_id = ? AND n = ?", (sid, page)).fetchone()
        scan_editable(p, error)
        return
    if row["state"] not in terminal:
        raise error(409, {"code": "running", "message": "документ ещё не распознан"})
    if db.execute("SELECT 1 FROM scan_pages WHERE scan_id = ? AND state IN ('done', 'layer') LIMIT 1",
                  (sid,)).fetchone() is None:
        raise error(409, {"code": "empty", "message": "в документе нет распознанного текста"})


def document_queue_check(db, uid, kinds, limit, error):
    query = scan_queue_query(uid, True) if kinds is None else translation_queue_query(uid, kinds, True)
    document_queue_limit(db.execute(*query).fetchone()[0], limit, kinds is not None, error)


def scan_pending_ids(db, uid, running, ids):
    if not ids:
        return []
    return [r["id"] for r in db.execute(*scan_pending_query(uid, running, ids))]


def scan_counts(db, ids):
    row = db.execute(*scan_progress_query(ids)).fetchone()
    return row[1], row[0]


def scan_slot(db, uid, running, outside, key, tasks):
    if scan_external(*outside, uid, key):
        return tasks is None
    occupied = db.execute(*scan_occupancy_query(uid, running)).fetchone() is not None
    if not occupied and tasks is not None:
        return scan_runners_idle(tasks[0], uid, tasks[1])
    return occupied


def scan_lines_source(db, uid, row, wanted, get, error):
    if db.execute(*scan_coordinates_query(row["id"], wanted, True)).fetchone() is None:
        return None
    try:
        conn = get(uid, row["connection_id"])
    except error:
        return None
    return None if conn.s06 else conn


def scan_launch_layer(db, uid, sid, row, queued, lookup, check, state, now):
    lines, private, refuse = lookup
    active, queue, capture = check
    failed, jobs, job = state
    conn = lines(uid, row)
    if conn is None:
        return False
    refuse(conn, private(sid))
    active(uid)
    queue(uid)
    db.execute(*scan_layer_start(row, queued))
    failed.pop(sid, None)
    jobs[sid] = job(id=sid, user_id=uid, conn=conn, stage_at=now(), epoch=capture(uid))
    return True


def scan_repeat_job(db, uid, sid, conn, model, mcp, terminal, error, services, private, create):
    media, sections, cleaner = services
    row, pages = scan_repeat_input(db, uid, sid, terminal, error)
    source = row["source_media_id"]
    files, media_ids = scan_repeat_files(source, pages)
    sections.require_repeat_target(uid, "scans", sid, mcp, source, *media_ids)
    if not all(f is not None and media.alive(uid, f) for f in files):
        raise error(404, media.GONE)
    if mcp is None:
        cleaner.refuse_ocr(conn, private(sid))
    elif private(sid):
        item = sections.media_source_item(uid, "ocr", mcp)
        if cleaner.is_external_url(item["url"]):
            raise error(409, {"code": "cleaner_ocr", "message": cleaner.OCR_PRIVATE})
    return create(uid, conn, model, row["name"], origin="section", source_media_id=source, pages=pages, mcp_source=mcp)


def translation_scan_route(uid, sid, conn, source, private, lookup, cleaner, error):
    if sid and private(sid):
        if source:
            external = cleaner.is_external_url(lookup(uid, "translate", source)["url"])
        else:
            external = cleaner.is_external(conn) and not (conn.cleaner or conn.routed)
        if external:
            raise error(409, {"code": "cleaner_ocr", "message": cleaner.OCR_PRIVATE})


def translation_scan_ready(db, uid, sid, unread):
    if sid is None:
        return False
    scan = db.execute("SELECT state FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL", (sid, uid)).fetchone()
    return scan is not None and scan["state"] == "done" and unread(sid) is None


def translation_enqueue_file(uid, engine, file, languages, parts, reader, enqueue):
    conn, model, mcp = engine
    kind, name, media_id = file
    text, pages, blocks = parts
    check, scan, create = enqueue
    sid = None
    if pages is not None:
        check(uid, "file")
        sid = scan(uid, reader[0], reader[1], name, origin="section", source_media_id=media_id, pages=pages)
    tid = create(uid, conn, model, kind=kind, name=name, source_lang=languages[0], target_lang=languages[1],
                 source=text, source_media_id=media_id, scan_id=sid, blocks=blocks, **translation_routes(mcp, reader, kind))
    return tid, sid
