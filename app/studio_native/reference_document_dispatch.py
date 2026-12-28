"""Очереди сканов и переводов и результаты распознавания страниц."""
from .reference_document_batches import scan_coordinates_query, translation_previews_query
from .reference_document_queries import scan_occupancy_query, translation_queue_query
from .reference_document_records import document_begin, scan_attachment_update, scan_queue_query, scan_store_page
from .reference_translation_jobs import translation_previews


def document_next_job(db, uid, lane):
    query = scan_queue_query(uid, False) if lane is None else translation_queue_query(uid, lane, False)
    return db.execute(*query).fetchone()


def document_start_job(db, job, translation):
    cursor = db.execute(*document_begin(job, translation))
    return cursor.fetchone() if translation else None


def scan_apply_revisions(db, job, check, updates):
    check(job)
    db.executemany(*updates)


def scan_has_running(db, running):
    return db.execute(*scan_occupancy_query(None, running)).fetchone() is not None


def scan_write_attachment(db, attachment, text):
    if query := scan_attachment_update(attachment, text, False):
        db.execute(*query)


def scan_complete_page(db, sid, n, state, text, reason, original):
    for query in scan_store_page(sid, n, state, text, reason, original):
        db.execute(*query)


def scan_line_pages(db, sid, wanted):
    return db.execute(*scan_coordinates_query(sid, wanted, False)).fetchall()


def translation_photo_heads(db, ids, maximum):
    query = translation_previews_query(ids)
    return translation_previews(db.execute(*query), maximum) if query else {}
