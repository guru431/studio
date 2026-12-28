"""Постраничное чтение архива и связанных записей. Таблицы и условия передаёт сервер."""


def archive_page(table, owner, live, last, limit):
    where = "" if last is None else " AND (created > ? OR (created = ? AND id > ?))"
    args = () if last is None else (last["created"], last["created"], last["id"])
    return (f"SELECT * FROM {table} WHERE user_id = ?{live}{where} ORDER BY created, id LIMIT ?",
            (owner, *args, limit))


def archive_gallery_page(query, owner, last, limit):
    after = (-1, "") if last is None else (last["created"], last["id"])
    return (f"SELECT * FROM ({query}) WHERE user_id = ? AND (created, id) > (?, ?)"
            " ORDER BY created, id LIMIT ?", (owner, *after, limit))


def archive_parts(kind, owner, rows, live):
    ids = tuple(r["id"] for r in rows)
    marks = ", ".join("?" * len(ids))
    if kind == "transcripts":
        sql = ("SELECT f.transcript_id, f.media_id, m.download_name FROM transcript_files f"
               " JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id"
               f" WHERE f.user_id = ? AND f.transcript_id IN ({marks}) ORDER BY f.rowid")
    elif kind == "scans":
        sql = ("SELECT scan_id, n, state, text, recognized, detail, media_id FROM scan_pages"
               f" WHERE user_id = ? AND scan_id IN ({marks}) ORDER BY scan_id, n")
    elif kind == "voices":
        sql = (f"SELECT * FROM voice_samples s WHERE user_id = ? AND voice_id IN ({marks})"
               f" AND {live} ORDER BY created, id")
    elif kind == "translations":
        return ("SELECT p.translation_id, t.kind = 'photo' AS photo, p.n, p.state, p.detail,"
                " CASE WHEN t.kind = 'photo' THEN p.source END AS source,"
                " CASE WHEN t.kind = 'photo' THEN p.text END AS text, p.box"
                " FROM translation_parts p JOIN translations t ON t.id = p.translation_id"
                f" WHERE p.translation_id IN ({marks}) ORDER BY p.translation_id, p.n", ids)
    else:
        raise ValueError("archive")
    return sql, (owner, *ids)


def archive_protected(table, owner, rows, policy):
    marks = ",".join("?" * len(rows))
    return (f"SELECT 1 FROM {table} WHERE user_id = ? AND id IN ({marks}) AND {policy}",
            (owner, *(r["id"] for r in rows)))


def archive_sources(source_ids):
    marks = ",".join("?" * len(source_ids))
    return f"SELECT count(*) FROM mcp_servers WHERE protected = 0 AND id IN ({marks})", tuple(source_ids)


def search_snippets(page, mark, tokens, match):
    marks = ",".join("?" * len(page))
    return ("SELECT rowid, snippet(search, 0, ?, ?, '…', ?) FROM search"
            f" WHERE search MATCH ? AND rowid IN ({marks})", (*mark, tokens, match, *(row["doc"] for row in page)))


def search_models(owner, trashed, unchosen):
    return ("SELECT DISTINCT d.section, d.model FROM search_docs d WHERE d.user_id = ?"
            f" AND d.model IS NOT NULL AND {trashed} AND {unchosen} ORDER BY d.section, d.model",
            (owner,) * (1 + trashed.count("?")))


def activity_replies(owner, answers):
    marks = ", ".join("?" * len(answers))
    return ("SELECT m.id, m.created, c.title FROM messages m JOIN chats c ON c.id = m.chat_id"
            f" WHERE c.user_id = ? AND c.deleted IS NULL AND m.id IN ({marks})", (owner, *answers))


def activity_gallery(query):
    return (f"SELECT * FROM ({query}) WHERE user_id = ? AND (finished >= ? OR (finished IS NULL"
            " AND status IN ('queued', 'running', 'waiting_gpu', 'saving')))"
            " GROUP BY mcp_job_id ORDER BY created DESC")


def activity_typical(table, column, model, recent):
    where, args = (f" AND {column} = ?", (model,)) if column and model else ("", ())
    return ("SELECT finished - MAX(created, COALESCE(LAG(finished) OVER (PARTITION BY user_id ORDER BY finished), created))"
            f" FROM (SELECT user_id, created, finished FROM {table} WHERE state = 'done' AND finished IS NOT NULL{where}"
            " ORDER BY finished DESC LIMIT ?)", (*args, recent))


def activity_minutes(usual, now, since):
    import math
    left = None if usual is None else usual - (now - since)
    return math.ceil(left / 60) if left is not None and left > 0 else None


def section_update(table, changes, item, owner):
    cols = ", ".join(f"{key} = ?" for key in changes)
    if table == "users":
        return f"UPDATE users SET {cols} WHERE id = ?", (*changes.values(), item)
    if table == "connections":
        return f"UPDATE connections SET {cols} WHERE id = ? AND user_id IS ?", (*changes.values(), item, owner)
    raise ValueError("update")
