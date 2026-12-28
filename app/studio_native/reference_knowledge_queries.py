"""Доступные базы, фрагменты поиска и отметки в «Знаниях»."""
import json


def knowledge_bases_query(uid, admin, mode, ids):
    if admin:
        clause, args = "b.deleted IS NULL AND (b.user_id = ? OR b.user_id IS NULL)", [uid]
    else:
        clause = ("b.deleted IS NULL AND (b.user_id = ? OR (b.user_id IS NULL AND "
                  "(NOT EXISTS (SELECT 1 FROM kb_rules r WHERE r.kb_id = b.id) OR EXISTS (SELECT 1 FROM kb_rules r"
                  " JOIN access_group_members m ON m.group_id = r.group_id WHERE r.kb_id = b.id AND m.user_id = ?))))")
        args = [uid, uid]
    if mode == "visible":
        return ("SELECT b.id FROM knowledge_bases b WHERE b.id IN (SELECT value FROM json_each(?)) AND " + clause,
                [json.dumps(list(ids)), *args])
    if mode == "all":
        return f"SELECT b.* FROM knowledge_bases b WHERE {clause} ORDER BY b.user_id IS NULL, b.created, b.rowid", args
    if mode == "any":
        return f"SELECT 1 FROM knowledge_bases b WHERE {clause} LIMIT 1", args
    raise ValueError("mode")


def knowledge_scope_query(uid, visible, attachments):
    sql, args = [], []
    if visible:
        sql.append("SELECT id, name FROM kb_documents WHERE deleted IS NULL AND kb_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(visible))
    if attachments:
        sql.append("SELECT id, name FROM kb_documents WHERE deleted IS NULL AND user_id = ?"
                   " AND attachment_id IN (SELECT value FROM json_each(?))")
        args.extend([uid, json.dumps(list(attachments))])
    return " UNION ALL ".join(sql), args


def knowledge_search_queries(match, docs, limit):
    ids = json.dumps(list(docs))
    words = ("SELECT c.id FROM kb_fts JOIN kb_chunks c ON c.id = kb_fts.rowid WHERE kb_fts MATCH ?"
             " AND c.doc_id IN (SELECT value FROM json_each(?)) ORDER BY bm25(kb_fts) LIMIT ?", [match, ids, limit])
    where = " FROM kb_chunks WHERE vector IS NOT NULL AND doc_id IN (SELECT value FROM json_each(?))"
    return words if match else None, ("SELECT 1" + where + " LIMIT 1", "SELECT id,vector" + where, [ids])


def knowledge_quota(usage, limits, text, original, secrets):
    count, chars, size = usage
    docs_max, chars_max, originals_max = limits
    return (count >= docs_max or chars + len(text) > chars_max
            or size + len(original) + len(secrets or b"") > originals_max)


def knowledge_groups(kb_id, groups, registered):
    clean = sorted(set(groups or []))
    if groups is not None:
        if not clean:
            raise ValueError("выберите хотя бы одну группу")
        known = {r[0] for r in registered(clean)}
        if known != set(clean):
            raise ValueError("такой группы нет")
    return clean, [(kb_id, g) for g in clean]


def knowledge_chat_bases(chat_id, ids):
    wanted = list(dict.fromkeys(ids))
    return wanted, [(chat_id, k) for k in wanted]


def knowledge_filter(opts, docs, dates, candidates):
    if opts.document_id:
        if opts.document_id not in dates:
            raise ValueError()
        return {opts.document_id: docs[opts.document_id]}, 1, None
    return {i: docs[i] for i in dates}, candidates if opts.recent else opts.limit, opts.limit if opts.recent else None


def knowledge_reveal(values, number):
    if isinstance(values, list) and 0 < number <= len(values) and isinstance(values[number - 1], str):
        return {"value": values[number - 1], "seconds": 120}


def knowledge_full(name, text, row):
    return {"name": name, "text": text, "original": bool(row and row[0]), "masked": bool(row and not row[0])}


def knowledge_reference(reference, n):
    att_id, _, digest = reference.partition(":")
    if n >= 1 and len(digest) == 64:
        return att_id, digest


def knowledge_hit_ids(hits):
    return list(dict.fromkeys(hit.doc_id for hit in hits))


def deadline_query(uid, doc_id, key, shared, done):
    if shared:
        key = "shared:" + key
    if done:
        return "INSERT OR IGNORE INTO kb_completed(user_id,doc_id,item) VALUES(?,?,?)", [uid, doc_id, key]
    if shared:
        return "DELETE FROM kb_completed WHERE doc_id=? AND item=?", [doc_id, key]
    return "DELETE FROM kb_completed WHERE user_id=? AND doc_id=? AND item=?", [uid, doc_id, key]


def deadline_lookup(uid, mode, shared):
    if mode == "deadlines":
        if shared:
            return "SELECT doc_id,substr(item,8) FROM kb_completed WHERE item LIKE 'shared:%'", []
        return "SELECT doc_id,item FROM kb_completed WHERE user_id=?", [uid]


def lookup_finish(result, mode, admin, cache, maximum):
    from .reference_knowledge_tasks import deadline_keys
    if isinstance(result, dict):
        if mode == "deadlines":
            deadline_keys(cache, ((item["id"], item["key"]) for item in result["items"]), maximum)
        result["may_mark_shared"] = admin
    return result
