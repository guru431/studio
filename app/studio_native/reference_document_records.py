"""Пакеты запросов, записываемые в транзакции скана или перевода."""
import json

from .reference_scan_jobs import scan_rows
from .reference_translation_jobs import translation_name, translation_rows


def scan_insert(identity, engine, document, pages):
    sid, uid, queued, now = identity
    conn, model, mcp = engine
    name, source, origin, attachment = document
    ready, rows = scan_rows(sid, uid, pages)
    return (("INSERT INTO scans(id, user_id, connection_id, model, name, source_media_id, origin,"
             " attachment_id, pages, done_pages, state, detail, created, mcp_source)"
             " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
             [sid, uid, conn.id if conn else None, model, name, source, origin, attachment, len(pages),
              ready, queued, now, json.dumps(mcp) if mcp else None]),
            ("INSERT INTO scan_pages(scan_id, user_id, n, media_id, state, text) VALUES (?, ?, ?, ?, ?, ?)", rows))


def scan_layer_start(row, queued):
    prior = json.dumps({k: row[k] for k in ("state", "detail", "finished")}, ensure_ascii=False)
    return ("UPDATE scans SET state = 'queued', detail = ?, finished = NULL, layer_prior = ? WHERE id = ?",
            [queued, prior, row["id"]])


def scan_layer_finish(prior, sid):
    if prior is not None and prior["layer_prior"] is not None:
        was = json.loads(prior["layer_prior"])
        return ("UPDATE scans SET state = ?, detail = ?, finished = ?, layer_prior = NULL WHERE id = ?",
                [was["state"], was["detail"], was["finished"], sid])


def scan_store_page(sid, n, state, text, reason, original):
    return (("UPDATE scan_pages SET state = ?, text = ?, detail = ?, recognized = ? WHERE scan_id = ? AND n = ?",
             [state, text, reason, original, sid, n]),
            ("UPDATE scans SET done_pages = done_pages + 1 WHERE id = ?", [sid]))


def scan_attachment_update(attachment, text, edited):
    if attachment is not None:
        rule = "message_id IS NULL" if edited else "(message_id IS NULL OR text IS NULL)"
        return "UPDATE attachments SET text = ?, chars = ? WHERE id = ? AND " + rule, [text, len(text), attachment]


def scan_queue_query(uid, count):
    what = "count(*)" if count else "id"
    order = "" if count else " ORDER BY created, rowid LIMIT 1"
    return f"SELECT {what} FROM scans WHERE user_id = ? AND state = 'queued'{order}", (uid,)


def document_restart(translations):
    if translations:
        return ("SELECT id, user_id, kind = 'photo' AND source IS NULL AS spotting FROM translations"
                " WHERE state IN ('working', 'cancelling')",
                "SELECT id, user_id, kind, connection_id, model, mcp_source, source IS NOT NULL AS has_source"
                " FROM translations WHERE state='queued' AND deleted IS NULL"
                " AND user_id IN (SELECT id FROM users WHERE disabled=0) ORDER BY created,rowid")
    return ("SELECT id, user_id, connection_id, state FROM scans s WHERE state IN ('working', 'cancelling')"
            " OR (state = 'queued' AND origin = 'chat'"
            " AND EXISTS (SELECT 1 FROM attachments a WHERE a.id = s.attachment_id AND a.message_id IS NOT NULL))",
            "SELECT s.id, s.user_id, s.connection_id, s.mcp_source, s.deleted, u.disabled"
            " FROM scans s JOIN users u ON u.id=s.user_id WHERE s.state='queued'"
            " ORDER BY s.created, s.rowid")


def document_begin(job, translations):
    if translations:
        return ("UPDATE translations SET state = 'working', detail = ?,"
                " cleaner_used = CASE WHEN ? THEN 1 ELSE cleaner_used END"
                " WHERE id = ? AND state = 'queued' AND finished IS NULL RETURNING *",
                [job.stage, job.conn is not None and (job.conn.cleaner or job.conn.routed), job.id])
    return "UPDATE scans SET state = 'working', detail = ? WHERE id = ?", [job.stage, job.id]


def document_outcome(id, state, detail, now, text, translations):
    table = "translations" if translations else "scans"
    return (f"UPDATE {table} SET state = ?, detail = ?, finished = ?, text = ? WHERE id = ? AND finished IS NULL",
            [state, detail, now, text, id])


_PARTS = ("INSERT INTO translation_parts(translation_id, n, source, sep, box, state)"
          " VALUES (?, ?, ?, ?, ?, 'waiting')")


def translation_insert(identity, engine, document, languages, source, blocks, maximum):
    tid, uid, queued, now = identity
    conn, model, mcp = engine
    kind, name, media, scan = document
    rows = translation_rows(tid, source, blocks, maximum)
    return (("INSERT INTO translations(id, user_id, kind, connection_id, model, source_lang, target_lang,"
             " name, source_media_id, scan_id, source, parts, state, detail, created, cleaner_used, mcp_source)"
             " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
             [tid, uid, kind, conn.id if conn else None, model, *languages, name, media, scan, source,
              len(rows), queued, now, int(conn is not None and (conn.cleaner or conn.routed)), json.dumps(mcp) if mcp else None]),
            (_PARTS, rows))


def translation_source(tid, source, rows):
    return ("UPDATE translations SET source = ?, parts = ? WHERE id = ?", [source, len(rows), tid]), (_PARTS, rows)


def translation_resume(tid, queued):
    return (("UPDATE translation_parts SET state = 'waiting', detail = NULL"
             " WHERE translation_id = ? AND state = 'failed'", [tid]),
            ("UPDATE translations SET state = 'queued', detail = ?, finished = NULL WHERE id = ?", [queued, tid]))


def translation_mcp_entry(uid, rid, meta, text, row, completed, maximum):
    source = meta["source"]
    done, now = completed
    return (("INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name,"
             " source, text, parts, done_parts, state, detail, created, finished)"
             " VALUES (?, ?, 'text', ?, ?, ?, ?, ?, ?, 1, 1, 'done', ?, ?, ?)",
             [rid, uid, row["model"] or row["server"], meta["source_lang"], meta["target_lang"],
              translation_name(source, maximum), source, text, done, row["created"], now]),
            ("INSERT INTO translation_parts(translation_id, n, source, text, state) VALUES (?, 1, ?, ?, 'done')",
             [rid, source, text]))


def translation_save_part(tid, n, text, failure):
    if failure is not None:
        return [("UPDATE translation_parts SET state = 'failed', detail = ? WHERE translation_id = ? AND n = ?",
                 [failure, tid, n])]
    return [("UPDATE translation_parts SET state = 'done', text = ?, detail = NULL WHERE translation_id = ? AND n = ?",
             [text, tid, n]),
            ("UPDATE translations SET done_parts = done_parts + 1 WHERE id = ?", [tid])]


def translation_previous(job, n):
    if n >= 2 and not (job.conn is not None and job.conn.cleaner):
        return ("SELECT source, text FROM translation_parts WHERE translation_id = ? AND n = ? AND state = 'done'",
                [job.id, n - 1])


def translation_trash(row, now):
    changes = [("UPDATE translations SET deleted = ? WHERE id = ?", [now, row["id"]])]
    if row["scan_id"] is not None and row["source_media_id"] is not None and not row["scan_shared"]:
        changes.append(("UPDATE scans SET deleted = ?, trashed_with_translation = 1"
                        " WHERE id = ? AND user_id = ? AND deleted IS NULL", [now, row["scan_id"], row["user_id"]]))
    return changes


def translation_remove_scan(uid, tid, scan):
    if scan is not None:
        return ("SELECT id, source_media_id, state, deleted FROM scans"
                " WHERE id = ? AND user_id = ? AND deleted IS NOT NULL AND trashed_with_translation = 1"
                " AND NOT EXISTS (SELECT 1 FROM translations WHERE user_id = ? AND scan_id = ? AND id != ?)",
                [scan, uid, uid, scan, tid])


def translation_remove(uid, tid):
    return (("DELETE FROM translations WHERE id = ?", [tid]),
            ("DELETE FROM mcp_section_jobs WHERE user_id = ? AND section = 'translate' AND id = ?"
             " AND json_extract(result, '$.translation_id') = id", [uid, tid]))
