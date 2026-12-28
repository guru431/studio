"""Группы корзины, блокировки связанных записей и расчёт занятого места."""
import json

from .reference_history_queries import hidden_records


def recycle_exclusions(kind, column):
    return f" AND {column} NOT IN (SELECT id FROM {kind.table} WHERE {kind.part})" if kind.part else ""


def recycle_group(kind, uid, item_id, live):
    table, group = kind.table, kind.group
    where = f" WHERE id = ?1 AND user_id = ?2 AND deleted IS NOT NULL{live}{recycle_exclusions(kind, 'id')}"
    if not group:
        return f"SELECT id FROM {table}{where}", (item_id, uid)
    return (f"WITH chosen AS (SELECT id, deleted, {group} FROM {table}{where})"
            f" SELECT t.id FROM {table} t JOIN chosen c ON t.user_id = ?2 AND t.deleted = c.deleted"
            f" AND (t.{group} = c.{group} OR (c.{group} IS NULL AND t.id = c.id))", (item_id, uid))


def recycle_locked(kind, uid, hidden):
    if kind.table not in ("scans", "translations"):
        return "", ()
    sub, args = hidden_records(uid, hidden, kind.table == "translations")
    return (f" AND id NOT IN ({sub})", args) if sub else ("", ())


def recycle_candidates(kind, uid):
    group = f", {kind.group}" if kind.group else ""
    return (f"SELECT id, deleted{group} FROM {kind.table} WHERE user_id = ? AND deleted IS NOT NULL"
            f"{recycle_exclusions(kind, 'id')}", (uid,))


def recycle_expired(kind, edge):
    suffix = f"deleted IS NOT NULL AND deleted < ?{recycle_exclusions(kind, 'id')}"
    return ((f"SELECT id, user_id FROM {kind.table} WHERE {suffix}", (edge,)),
            f"SELECT 1 FROM {kind.table} WHERE id = ? AND {suffix}")


def recycle_restore(kind, uid, ids):
    return (f"UPDATE {kind.table} SET deleted = NULL WHERE user_id = ?"
            " AND id IN (SELECT value FROM json_each(?))", (uid, json.dumps(ids)))


def failed_counts(failed, uid):
    queries = [f"SELECT COUNT(*) FROM {table} WHERE user_id = ?1 AND deleted IS NULL AND {where}"
               for table, where in failed.items()]
    return " UNION ALL ".join(queries), (uid,)


def failed_writes(sections, tables, failed, uid, now):
    return [(f"UPDATE {table} SET deleted = ? WHERE user_id = ? AND deleted IS NULL AND {failed[table]}", (now, uid))
            for table in (tables[section] for section in dict.fromkeys(sections))]


def gallery_space(photos, videos, hidden, uid, limit):
    queries = []
    for name, section, source, keys in (
            ("mcp_photo", "photo", photos, "json_extract(t.photo, '$.source_media_id'), json_extract(t.photo, '$.mask_media_id')"),
            ("mcp_video", "video", videos, "t.source_media_id")):
        if section not in hidden:
            sql = (f"SELECT t.id, t.prompt, SUM(m.size) AS bytes FROM ({source}) t JOIN media m"
                   f" ON m.user_id = t.user_id AND m.id IN (t.media_id, {keys})"
                   " WHERE t.user_id = ? AND t.media_id IS NOT NULL GROUP BY t.id ORDER BY bytes DESC LIMIT ?")
            queries.append((name, sql, (uid, limit)))
    return queries
