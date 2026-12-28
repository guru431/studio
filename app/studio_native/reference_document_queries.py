"""Запросы к страницам сканов, очередям перевода и документам индексатора."""


def _marks(seq):
    return ", ".join("?" * len(seq))


def scan_pending_query(uid, running, attachments):
    return (f"SELECT id FROM scans WHERE user_id = ? AND state IN ({_marks(running)})"
            f" AND attachment_id IN ({_marks(attachments)}) ORDER BY created, rowid", [uid, *running, *attachments])


def scan_progress_query(ids):
    return ("SELECT count(*), coalesce(sum(state != 'waiting'), 0) FROM scan_pages"
            f" WHERE scan_id IN ({_marks(ids)}) AND state != 'layer'", list(ids))


def scan_occupancy_query(uid, running):
    owner = "user_id = ? AND " if uid is not None else ""
    return (f"SELECT 1 FROM scans WHERE {owner}state IN ({_marks(running)}) LIMIT 1",
            [uid, *running] if uid is not None else list(running))


def scan_retry_query(sid, page):
    where = "state IN ('failed', 'waiting')" if page is None else "n = ? AND state = 'failed'"
    return f"SELECT n, state FROM scan_pages WHERE scan_id = ? AND {where}", [sid] if page is None else [sid, page]


def scan_retry_updates(sid, pages, row, queued):
    from .reference_scan_jobs import scan_retry
    numbers, counted = scan_retry(pages)
    changes = [
        ("UPDATE scan_pages SET state = 'waiting', text = NULL, detail = NULL"
         f" WHERE scan_id = ? AND n IN ({_marks(numbers)})", [sid, *numbers]),
        ("UPDATE scans SET state = 'queued', detail = ?, finished = NULL, done_pages = done_pages - ?,"
         " layer_prior = NULL WHERE id = ?", [queued, counted, sid]),
    ]
    if row["attachment_id"] is not None:
        changes.append(("UPDATE attachments SET text = NULL, chars = 0 WHERE id = ?"
                        " AND (message_id IS NULL OR ? != 'done')", [row["attachment_id"], row["state"]]))
    return changes


def translation_queue_query(uid, kinds, count):
    what = "count(*)" if count else "id"
    order = "" if count else " ORDER BY created, rowid LIMIT 1"
    return (f"SELECT {what} FROM translations WHERE user_id = ? AND state = 'queued'"
            f" AND kind IN ({_marks(kinds)}){order}", [uid, *kinds])


def translation_columns(blocked, chars):
    head = ("(SELECT substr({0}, 1, %d) FROM translation_parts WHERE translation_id = translations.id AND n = 1)"
            % chars)
    return ("id, user_id, kind, connection_id, model, source_lang, target_lang, detected_lang, result_lang, name,"
               " source_media_id, scan_id, parts, done_parts, state, detail, created, finished, cleaner_used, mcp_source,"
               f" {blocked} AS mcp_share_blocked,"
               f" source IS NOT NULL AS has_source, {head.format('source')} AS source_head,"
               f" {head.format('text')} AS text_head,"
               " kind = 'file' AND EXISTS (SELECT 1 FROM translation_parts WHERE translation_id = translations.id"
               " AND n = 1 AND instr(box, '\"layout\"') > 0) AS has_layout,"
               # скан записи нужен и другой живой (повтор берёт тот же скан): удаление этой его не уносит (`purge`)
               " scan_id IS NOT NULL AND EXISTS (SELECT 1 FROM translations AS o WHERE o.user_id = translations.user_id"
               " AND o.scan_id = translations.scan_id AND o.id != translations.id AND o.deleted IS NULL) AS scan_shared")


def translation_parts_query(tid, kind, start):
    full = start == 0 or kind == "photo"
    return ("SELECT n, CASE WHEN ? OR state != 'waiting' THEN source END AS source, sep, box, text, state, detail"
            " FROM translation_parts WHERE translation_id = ? AND n > ? ORDER BY n", [full, tid, start])


def knowledge_index_queries():
    eligible = ("kb_documents.deleted IS NULL AND (kb_id IS NULL OR EXISTS (SELECT 1 FROM knowledge_bases b"
                " WHERE b.id=kb_documents.kb_id AND b.deleted IS NULL)) AND (kb_documents.user_id IS NULL OR EXISTS"
                " (SELECT 1 FROM users u WHERE u.id=kb_documents.user_id AND u.disabled=0))")
    rebuild = "UPDATE kb_documents SET state = 'queued' WHERE " + eligible
    return {
        "rebuild": rebuild,
        "next": "SELECT id,user_id FROM kb_documents WHERE state = 'queued' AND " + eligible + " ORDER BY created LIMIT 1",
        "active": "SELECT 1 FROM kb_documents WHERE id=? AND " + eligible,
        "missing": (rebuild + " AND state = 'ready' AND attachment_id IS NULL"
                    " AND EXISTS (SELECT 1 FROM kb_chunks WHERE doc_id = kb_documents.id AND vector IS NULL)"),
    }


def knowledge_document_query(ident, by_base):
    key = "kb_id" if by_base else "id"
    return f"SELECT * FROM kb_documents WHERE {key} = ? AND deleted IS NULL ORDER BY created, rowid", [ident]
