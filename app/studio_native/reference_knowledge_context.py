"""Эталон окна модели, личной памяти и поиска по документам знаний."""
from .reference_agent_json import json_encode


def chat_window_result(manual, fallback, listed, read, rotating, known):
    if listed is not None:
        return (min(manual, listed) if manual is not None else listed), known is None or known[0] != listed
    if rotating:
        return (manual if manual is not None else fallback), False
    if not read and known is not None and known[0] is not None:
        return known[0], False
    return fallback, False


def chat_window_store(cache, key, model, lengths, retry, maximum, now):
    if lengths is not None or retry:
        while cache and len(cache) >= maximum:
            del cache[next(iter(cache))]
        cache[key] = (now(), lengths)
    return (False, None) if lengths is None else (True, lengths.get(model))


def chat_fact_write(cid, model, now, value, ratio):
    column = "window"
    if ratio is not None:
        column = "ratio"
        row, blend = ratio
        if row is not None and row[0] is not None:
            value = row[0] + blend * (value - row[0])
    return (f"INSERT INTO model_facts(connection_id, model, {column}, updated) VALUES (?, ?, ?, ?)"
            f" ON CONFLICT(connection_id, model) DO UPDATE SET {column} = excluded.{column},"
            " updated = excluded.updated", (cid, model, value, now))


def _memory(uid, project):
    if project is None:
        return "user_memory", "user_id", uid
    return "chat_project_memory", "project_id", project


def chat_memory_query(uid, project, operation):
    table, column, scope = _memory(uid, project)
    if operation == "enabled":
        if project is None:
            return "SELECT memory_on FROM users WHERE id = ?", (uid,)
        return "SELECT memory_on FROM chat_projects WHERE user_id = ? AND id = ?", (uid, project)
    fields = {"list": "id, text_enc, created", "ids": "id", "count": "COUNT(*)"}[operation]
    order = " ORDER BY created DESC, rowid DESC" if operation == "list" else ""
    return f"SELECT {fields} FROM {table} WHERE {column} = ?{order}", (scope,)


def chat_memory_write(uid, project, item, entry):
    table, column, scope = _memory(uid, project)
    if entry is None:
        return f"DELETE FROM {table} WHERE id = ? AND {column} = ?", (item, scope)
    return f"INSERT INTO {table}(id, {column}, text_enc, created) VALUES (?, ?, ?, ?)", (item, scope, *entry)


def chat_memory_items(rows, decrypt, invalid, unreadable):
    out = []
    for row in rows:
        try:
            text = decrypt(row["text_enc"])
        except invalid:
            text = unreadable
        out.append({"id": row["id"], "text": text, "created": row["created"]})
    return out


def knowledge_private(row, routed, protected):
    return bool(row and row["attachment_id"] and
                (row["protected_used"] or routed(row["attachment_id"])
                 or protected(row["user_id"], row["media_id"])))


def knowledge_vector_access(conn, protected, active, trusted):
    if not (protected or (conn is not None and conn.routed)):
        return True
    found = active()
    return found is None or trusted(found[1])


def knowledge_source_ready(conn, internal, blocked, trusted):
    return conn is not None and conn.proxied and not blocked(conn) and (not internal or trusted(conn))


def knowledge_document_writes(doc, parent, uid, name, text, now, original):
    column = "attachment_id" if original is None else "kb_id"
    writes = [(f"INSERT INTO kb_documents(id, {column}, user_id, name, chars, state, created)"
               " VALUES (?, ?, ?, ?, ?, 'queued', ?)", (doc, parent, uid, name, len(text), now))]
    if original is not None:
        writes.append(("INSERT INTO kb_originals(doc_id,original,secrets,size) VALUES (?,?,?,?)", (doc, *original)))
    return writes


def knowledge_quota_query(owner):
    return ("SELECT count(*), coalesce(sum(chars), 0),"
            " (SELECT coalesce(sum(length(o.original) + coalesce(length(o.secrets),0)),0)"
            " FROM kb_originals o JOIN kb_documents d ON o.doc_id=d.id WHERE d.user_id=?)"
            " FROM kb_documents WHERE user_id = ? AND kb_id IS NOT NULL", (owner, owner))


def knowledge_linked(rows):
    return {r["attachment_id"]: r["id"] for r in rows}


def knowledge_chunk_query(uid, chat, doc, n, visible):
    if doc is None:
        return None
    sql = "SELECT text FROM kb_chunks WHERE doc_id = ? AND n = ?"
    args = [doc["id"], n]
    if doc["kb_id"] is not None:
        if not visible(uid, [doc["kb_id"]]):
            return None
    elif doc["user_id"] != uid:
        return None
    else:
        sql += " AND EXISTS (SELECT 1 FROM attachments a JOIN messages m ON m.id = a.message_id WHERE a.id = ? AND m.chat_id = ?)"
        args.extend([doc["attachment_id"], chat])
    return sql, args


def knowledge_ranked_query(words, similar, k, maximum):
    from .reference import fuse
    best = dict(fuse([words, similar], k, maximum))
    if not best:
        return None
    return best, ("SELECT id, doc_id, n, text FROM kb_chunks WHERE id IN (SELECT value FROM json_each(?))",
                  (json_encode(list(best)),))


def knowledge_intro_query(docs):
    return ("SELECT id,created,(SELECT substr(text,1,500) FROM kb_chunks c"
            " WHERE c.doc_id=d.id AND n=1) AS intro FROM kb_documents d"
            " WHERE id IN (SELECT value FROM json_each(?))", (json_encode(list(docs)),))


def knowledge_deadline(rows, key):
    return any(row["key"] == key for row in rows)


def knowledge_verify_bases(uid, bases, visible):
    ids = [base["id"] for base in bases]
    return ids == visible(uid, ids)
