"""Записи перевода, очередь, глоссарий и связь со сканом."""
from .reference_document_batches import (
    translation_expired_scan, translation_restore_query, translation_scan_notice, translation_set_glossary,
    translation_subtitle_updates,
)
from .reference_document_queries import translation_parts_query
from .reference_document_records import (
    document_outcome, document_restart, translation_insert, translation_mcp_entry, translation_previous,
    translation_remove, translation_remove_scan, translation_resume, translation_save_part, translation_source,
    translation_trash,
)
from .reference_reading import joined_translation
from .reference_translation_jobs import translation_context, translation_parts
from .reference_translation_pieces import translation_detail, translation_preferences


def translation_create(db, identity, engine, document, languages, material, maximum):
    record, entries = translation_insert(identity, engine, document, languages, *material, maximum)
    db.execute(*record)
    db.executemany(*entries)
    return len(entries[1])


def translation_store_source(db, tid, source, rows):
    record, entries = translation_source(tid, source, rows)
    db.execute(*record)
    db.executemany(*entries)


def translation_joined(db, tid):
    parts = db.execute("SELECT state, text, sep FROM translation_parts WHERE translation_id = ? ORDER BY n", (tid,))
    return joined_translation(parts)


def translation_finish(db, tid, status, detail, now):
    query = document_outcome(tid, status, detail, now, translation_joined(db, tid) or None, True)
    return bool(db.execute(*query).rowcount)


def translation_preferences_read(db, uid):
    rows = db.execute("SELECT term, translation FROM translate_glossary WHERE user_id = ? ORDER BY n", (uid,))
    tone = db.execute("SELECT translate_tone FROM users WHERE id = ?", (uid,)).fetchone()
    return translation_preferences(rows, tone)


def translation_preferences_write(db, uid, body):
    erase, insert, tone = translation_set_glossary(uid, body)
    db.execute(*erase)
    db.executemany(*insert)
    db.execute(*tone)
    return len(insert[1])


def translation_scan_status(db, row, review, unread):
    if row["scan_id"] is None or row["source"] is None:
        return None
    scan = db.execute("SELECT pages FROM scans WHERE id = ?", (row["scan_id"],)).fetchone()
    if scan is None:
        return None
    pages = db.execute("SELECT n, state, detail FROM scan_pages WHERE scan_id = ?"
                       " AND state IN ('done', 'layer', 'failed')", (row["scan_id"],)).fetchall()
    return translation_scan_notice(row["source"], scan, pages, review, unread)


def translation_record_part(db, tid, n, text, failure):
    for query in translation_save_part(tid, n, text, failure):
        db.execute(*query)


def translation_record_subtitles(db, tid, waiting, firsts, lang):
    completed = db.execute("SELECT n,text FROM translation_parts WHERE translation_id=? AND state='done'", (tid,))
    for n, value, duplicate in translation_subtitle_updates(waiting, firsts, completed, lang):
        if duplicate:
            translation_record_part(db, tid, n, value, None)
        else:
            db.execute("UPDATE translation_parts SET text=? WHERE translation_id=? AND n=?", (value, tid, n))


def translation_prior_text(db, job, n, source, limit, sentences):
    query = translation_previous(job, n)
    if query is None:
        return ""
    return translation_context(db.execute(*query).fetchone(), source, limit, sentences)


def translation_requeue(db, tid, queued):
    for query in translation_resume(tid, queued):
        db.execute(*query)


def translation_recover(db, finish, interrupted, reader, lease_lost, error):
    rows = db.execute(document_restart(True)[0]).fetchall()
    for row in rows:
        finish(row["id"], "error", interrupted)
        if row["spotting"]:
            try:
                lease_lost(row["user_id"], reader(row["user_id"], gate=False)[0].id)
            except error:
                pass
    return len(rows)


def translation_restore_queue(db, jobs, handlers, finish, lane_of, error):
    source_of, photo_reader, job_type, now = handlers
    rows = db.execute(document_restart(True)[1]).fetchall()
    lanes = set()
    for row in rows:
        uid = row["user_id"]
        try:
            conn, model, source = source_of(uid, row, gate=False)
            reader = photo_reader(uid, gate=False) if row["kind"] == "photo" and not row["has_source"] else (None, None)
        except error as exc:
            finish(row["id"], "error", exc.detail["message"])
            continue
        jobs[row["id"]] = job_type(id=row["id"], user_id=uid, conn=conn, model=model, ocr_conn=reader[0],
                                    ocr_model=reader[1], stage_at=now(), mcp_source=source)
        lanes.add((uid, lane_of(row["kind"])))
    return lanes


def translation_import(db, uid, rid, meta, text, stamp, maximum):
    row = db.execute("SELECT j.created, j.model, j.server FROM mcp_section_jobs j JOIN mcp_servers s"
                     " ON s.id = j.server_id AND s.protected = 0 WHERE j.user_id = ? AND j.id = ?", (uid, rid)).fetchone()
    if row is None:
        return False
    done, now = stamp
    for query in translation_mcp_entry(uid, rid, meta, text, row, (done, now()), maximum):
        db.execute(*query)
    return True


def translation_fetch(db, tid, row, start, render, job):
    query = translation_parts_query(tid, row["kind"], start)
    parts = translation_parts(db.execute(*query), False)
    out = translation_detail(row, render(row), parts, job)
    if start == 0:
        out["source"] = db.execute("SELECT source FROM translations WHERE id = ?", (tid,)).fetchone()[0]
    return out


def translation_discard(db, row, now):
    for query in translation_trash(row, now):
        db.execute(*query)


def translation_restore_scans(db, uid, ids, condition, reindex):
    scans = []
    for (sid,) in db.execute(*translation_restore_query(uid, ids, condition)).fetchall():
        db.execute("UPDATE scans SET deleted = NULL, trashed_with_translation = 0 WHERE id = ? AND user_id = ?", (sid, uid))
        reindex("ocr", sid)
        scans.append(sid)
    return scans


def translation_purge(db, uid, tid, expires, terminal, error):
    row = db.execute("SELECT scan_id, source_media_id FROM translations WHERE id = ? AND user_id = ?", (tid, uid)).fetchone()
    if row is None:
        return None
    scan = None
    if query := translation_remove_scan(uid, tid, row["scan_id"]):
        scan = translation_expired_scan(db.execute(*query).fetchone(), expires, terminal, error)
    for query in translation_remove(uid, tid):
        db.execute(*query)
    return scan, row["source_media_id"]
