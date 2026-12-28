"""Scanning state transitions and page selections on the active database."""


def scan_job_detail(db, stage, scan_id):
    db.execute("UPDATE scans SET detail = ? WHERE id = ? AND state = 'working'", (stage, scan_id))


def scan_update_name(db, name, scan_id):
    db.execute("UPDATE scans SET name = ? WHERE id = ?", (name, scan_id))


def scan_move_to_trash(db, now, scan_id):
    db.execute("UPDATE scans SET deleted = ?, trashed_with_translation = 0 WHERE id = "
               "?", (now, scan_id))


def scan_remove_record(db, scan_id):
    db.execute("DELETE FROM scans WHERE id = ?", (scan_id,))


def scan_chat_attachment(db, attachment, uid, name, media_id, text, chars, now):
    db.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created) "
               "VALUES (?, ?, NULL, 'document', ?, ?, ?, ?, ?)", (attachment, uid, name, media_id, text, chars, now))


def scan_attach_page(db, media_id, scan_id, page):
    db.execute("UPDATE scan_pages SET media_id = ? WHERE scan_id = ? AND n = ?", (media_id, scan_id, page))


def scan_save_coordinates(db, boxes, scan_id, page):
    db.execute("UPDATE scan_pages SET boxes = ? WHERE scan_id = ? AND n = ?", (boxes, scan_id, page))


def scan_page_records(db, scan_id):
    return db.execute("SELECT n, state, text, detail, media_id, recognized IS NOT NULL AS edited FROM scan_pages "
               "WHERE scan_id = ? ORDER BY n", (scan_id,))


def scan_recognized_pages(db, scan_id):
    return db.execute("SELECT n, text, detail, recognized FROM scan_pages WHERE scan_id = ? AND state IN ('done', "
               "'layer') AND text IS NOT NULL", (scan_id,)).fetchall()


def scan_waiting_pages(db, scan_id):
    return db.execute("SELECT n, media_id FROM scan_pages WHERE scan_id = ? AND state = 'waiting' ORDER BY "
               "n", (scan_id,)).fetchall()


def scan_job_record(db, scan_id):
    return db.execute("SELECT * FROM scans WHERE id = ?", (scan_id,)).fetchone()


def scan_cancel_state(db, scan_id, uid):
    return db.execute("SELECT state FROM scans WHERE id = ? AND user_id = ? AND deleted IS "
               "NULL", (scan_id, uid)).fetchone()


def scan_purge_record(db, scan_id, uid):
    return db.execute("SELECT id, source_media_id FROM scans WHERE id = ? AND user_id = ?", (scan_id, uid)).fetchone()


def scan_layer_pages(db, scan_id):
    return db.execute("SELECT n, state, text, recognized, boxes, media_id FROM scan_pages WHERE scan_id = ? ORDER "
               "BY n", (scan_id,)).fetchall()


def scan_first_page(db, scan_id):
    return db.execute("SELECT min(n) FROM scan_pages WHERE scan_id = ?", (scan_id,)).fetchone()[0]


def scan_fail_publication(db, detail, now, scan_id):
    return db.execute("UPDATE scans SET state='error', detail=?, finished=? WHERE id=? AND finished IS NULL "
               "RETURNING attachment_id", (detail, now, scan_id)).fetchone()
