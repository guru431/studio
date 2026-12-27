"""Условия чтения истории. Имена таблиц и столбцов берутся только из кода."""


def lock_expired(row, now, grace):
    return bool(row and row["screen_lock"] and
                (row["seen"] is None or now - row["seen"] > row["screen_lock_timeout"] + grace))


def lock_selection(values, sections):
    selected = set(values)
    return set(sections) if "*" in selected else selected


def hidden_records(uid, closed, translations):
    if translations:
        if "ocr" in closed:
            return ("SELECT id FROM translations WHERE user_id = ? AND scan_id IS NOT NULL AND source_media_id IS NULL",
                    (uid,))
        if "chat" in closed:
            return ("SELECT t.id FROM translations t JOIN scans s ON s.id=t.scan_id AND s.user_id=t.user_id"
                    " WHERE t.user_id=? AND s.origin='chat'", (uid,))
        return "", ()
    parts = []
    if "chat" in closed:
        parts.append("SELECT id FROM scans WHERE user_id = ? AND origin = 'chat'")
    if "translate" in closed:
        parts.append("SELECT scan_id FROM translations WHERE user_id = ? AND scan_id IS NOT NULL")
    return " UNION ".join(parts), (uid,) * len(parts)


def search_queries(uid, body, match, project_access, hidden, interval, clauses):
    known, trashed, unchosen = clauses
    where = ["d.user_id = ?", known, trashed, unchosen]
    args = [uid] * (1 + trashed.count("?"))
    if body.project_id is not None:
        where.extend(("d.section = 'chat'", "d.part <> 'title'",
                      "d.item IN (SELECT id FROM chats WHERE project_id = ? AND user_id = ? AND deleted IS NULL"
                      " AND (protected_used = 0 OR ?))"))
        args.extend((body.project_id, uid, project_access))
    if hidden:
        where.append("d.section NOT IN (" + ",".join("?" for _ in hidden) + ")")
        args.extend(hidden)
        for section in ("ocr", "translate"):
            sub, extra = hidden_records(uid, hidden, section == "translate")
            if sub:
                where.append(f"NOT (d.section = '{section}' AND d.item IN ({sub}))")
                args.extend(extra)
    for column, value in (("section", body.section), ("model", body.model)):
        if value:
            where.append(f"d.{column} = ?")
            args.append(value)
    for condition, stamp in zip(("d.created >= ?", "d.created < ?"), interval):
        if stamp is not None:
            where.append(condition)
            args.append(stamp)
    if match:
        source = "search CROSS JOIN search_docs d ON d.id = search.rowid"
        where.insert(0, "search MATCH ?")
        args.insert(0, match)
    else:
        source = "search_docs d"
    cond = " AND ".join(where)
    previous, cursor = None, ""
    if body.before is not None:
        cursor = " AND (d.created, d.item, d.part) < (?, ?, ?)"
        args.extend((body.before.created, body.before.item, body.before.part))
        previous = (f"SELECT DISTINCT d.item FROM {source} WHERE {cond} AND d.section = 'chat'"
                    " AND (d.created, d.item, d.part) >= (?, ?, ?)")
    sql = (f"SELECT d.id AS doc, d.section, d.item, d.part, d.model, d.created FROM {source}"
           f" WHERE {cond}{cursor} ORDER BY d.created DESC, d.item DESC, d.id DESC")
    return previous, sql, args


def search_detail_query(section, count, titles, thumbnails):
    table, column = titles[section]
    fields, joins = "", ""
    if section == "chat":
        fields = ", COALESCE(am.id, m.id) AS message, CASE WHEN am.id IS NOT NULL THEN a.name END AS attachment"
        joins = (" LEFT JOIN messages m ON m.id = d.part AND m.chat_id = t.id AND d.part <> 'title'"
                 " LEFT JOIN attachments a ON a.id = d.part AND a.user_id = d.user_id AND d.part <> 'title'"
                 " LEFT JOIN messages am ON am.id = a.message_id AND am.chat_id = t.id")
    elif section in thumbnails:
        fields = ", md.id AS thumbnail"
        joins = (f" LEFT JOIN media md ON md.id = t.{thumbnails[section]} AND md.user_id = t.user_id"
                 " AND md.has_thumb = 1 AND md.mime LIKE 'image/%'")
    return (f"SELECT d.id AS doc, t.{column} AS title{fields} FROM search_docs d NOT INDEXED"
            f" LEFT JOIN {table} t ON t.id = d.item AND t.user_id = d.user_id AND t.deleted IS NULL{joins}"
            f" WHERE d.user_id = ? AND d.id IN ({','.join('?' * count)})")


def history_cursor(projection, uid, extra_args, before, before_id, after, limit):
    table, columns, extra = projection
    if after is not None:
        return (f"SELECT * FROM (SELECT {columns} FROM {table} WHERE user_id = ?{extra}"
                " AND (created > ? OR (created = ? AND id > ?)) ORDER BY created, id LIMIT ?)"
                " ORDER BY created DESC, id DESC",
                [uid, *extra_args, after[0], after[0], after[1], limit])
    if before is None:
        where, args = "", ()
    elif before_id is None:
        where, args = " AND created < ?", (before,)
    else:
        where, args = " AND (created < ? OR (created = ? AND id < ?))", (before, before, before_id)
    return (f"SELECT {columns} FROM {table} WHERE user_id = ?{extra}{where}"
            " ORDER BY created DESC, id DESC LIMIT ?", [uid, *extra_args, *args, limit])


def job_queries(table, columns, current, finished, sub):
    skip = " AND deleted IS NULL" + (f" AND id NOT IN ({sub})" if sub else "")
    prefix = f"SELECT {columns} FROM {table} WHERE user_id = ? AND state IN "
    return (prefix + f"({', '.join('?' * current)}){skip} ORDER BY created DESC",
            prefix + f"({', '.join('?' * finished)}) AND finished >= ?{skip} ORDER BY finished DESC LIMIT ?")
