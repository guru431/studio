"""Запросы для списка заданий и корзины. Имена таблиц задаются только сервером."""
from .reference_history_queries import hidden_records


def active_accounts(running, gallery, alive):
    queries = [f"SELECT 1 FROM {table} WHERE user_id = u.id AND deleted IS NULL"
               f" AND state IN ({', '.join('?' for _ in statuses)})" for table, statuses in running.items()]
    queries.extend(("SELECT 1 FROM messages m JOIN chats c ON c.id = m.chat_id WHERE c.user_id = u.id"
                    " AND c.deleted IS NULL AND m.status = 'streaming' AND (m.via = 'server' OR m.alive_at > ?)",
                    "SELECT 1 FROM mcp_section_jobs WHERE user_id = u.id AND status IN ("
                    + ', '.join('?' for _ in gallery) + ')'))
    args = [*(status for statuses in running.values() for status in statuses), alive, *sorted(gallery)]
    return "SELECT u.id FROM users u WHERE EXISTS (" + " UNION ALL ".join(queries) + ")", args


def history_queries(uid, hidden, ident, tables):
    queries = []
    for section, table in tables.items():
        if section in hidden:
            continue
        where, values = "user_id=? AND deleted IS NULL", [uid]
        if ident:
            where += " AND id=?"
            values.append(ident)
        if table in ("scans", "translations"):
            omit, args = hidden_records(uid, hidden, table == "translations")
            if omit:
                where += f" AND id NOT IN ({omit})"
                values.extend(args)
        counts = (f"SELECT count(*), coalesce(sum(state='queued'),0) FROM {table} WHERE {where}"
                  " AND finished IS NULL")
        items = (f"SELECT id, created, finished, state FROM {table} WHERE {where}"
                 " ORDER BY finished IS NULL DESC, created DESC, id LIMIT ?")
        queries.append((section, counts, items, values))
    return queries


def visible_jobs(items, hidden):
    return [i for i in items if i["section"] not in hidden]


def job_results(item, text, files):
    if text:
        item["result_text"] = text
    for mid, name in files:
        item.setdefault("results", []).append({"name": name or item["section"], "id": mid})


def trash_query(kind, alone, locked):
    cols = ", ".join(dict.fromkeys(("id", "deleted", *([kind.group] if kind.group else []), kind.column)))
    sized = (f"(SELECT COALESCE(SUM(size), 0) FROM media WHERE user_id = t.user_id"
             f" AND id IN ({kind.files.replace(':id', 't.id')}))")
    return (f"SELECT {cols}, {sized} AS bytes FROM {kind.table} t WHERE user_id = ? AND deleted IS NOT NULL"
            f"{kind.live}{alone}{locked} ORDER BY created, id")


def storage_queries(kind, alone, locked):
    sized = (f"(SELECT COALESCE(SUM(size), 0) FROM media WHERE user_id = t.user_id"
             f" AND id IN ({kind.files.replace(':id', 't.id')}))")
    group = f"t.{kind.group}, t.deleted" if kind.group else "t.id"
    top = (f"SELECT * FROM (SELECT t.id, t.{kind.column}, {sized} AS bytes FROM {kind.table} t"
           f" WHERE t.user_id = ? AND t.deleted IS NULL{locked}) WHERE bytes > 0 ORDER BY bytes DESC LIMIT ?")
    total = ("SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM ("
             f"SELECT SUM({sized}) AS bytes FROM {kind.table} t"
             f" WHERE t.user_id = ? AND t.deleted IS NOT NULL{kind.live}{alone} GROUP BY {group})")
    return top, total


def takeout_media_query(sections, refs, extra_refs, protected):
    parts = [f"SELECT {col} FROM {table} WHERE user_id = ?{extra}"
             for table, cols, extra in (r for s in sections if s in refs for r in (refs[s], *extra_refs.get(s, ())))
             for col in cols]
    if parts:
        return ("SELECT id, rel_path, mime, size, download_name, created FROM media WHERE user_id = ?"
                f" AND id IN ({' UNION '.join(parts)}) AND NOT EXISTS (SELECT 1 FROM ({protected}) a"
                " WHERE a.media_id = media.id AND a.user_id = media.user_id) ORDER BY created, id", len(parts) + 1)


def takeout_filenames(rows, extensions, out):
    for r in rows:
        out[r["id"]] = f"files/{r['id']}{extensions.get(r['mime'], '.bin')}"
    return out
