"""Записи media, очередь удаления, личные файлы и ссылки."""
from .reference_agent_json import json_encode
from .reference_bounded_body import media_selected
from .reference_dialog_queries import studio_files_query
from .reference_media_inventory import media_archive_rows, media_pending, media_purged, media_unknown
from .reference_media_records import media_orphan_batch, media_purge_values, media_waiting_filter
from .reference_media_stream import media_purge_query

_QUEUE = "INSERT OR IGNORE INTO purge(media_id, user_id, rel_path, queued) VALUES (?, ?, ?, ?)"


def media_assign(db, mid, uid, rel, record, created):
    mime, size, thumb, name = record
    db.execute("INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created)"
               " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (mid, uid, rel, mime, size, int(thumb), name, created))
    db.execute("DELETE FROM purge WHERE media_id = ?", (mid,))


def media_queue_files(db, uid, rows, now):
    db.executemany(_QUEUE, media_purge_values(uid, rows, now))


def media_mark_removed(db, rows, missed):
    removed, failed = media_purged(rows, missed)
    db.executemany("DELETE FROM purge WHERE media_id = ?", removed)
    db.executemany("UPDATE purge SET tries = tries + 1 WHERE media_id = ?", failed)
    return len(failed)


def media_batch_paths(db, uid, saving):
    return media_pending(db.execute(*media_purge_query(uid)), saving)


def media_count_waiting(db, uid, saving):
    where, args = media_waiting_filter(uid, saving)
    return tuple(db.execute(f"SELECT COUNT(*), MIN(queued) FROM purge {where}", args).fetchone())


def media_sweep(db, version, registry, selection, saving, now, limits):
    age, limit = limits
    columns = db.execute("SELECT m.name, p.name FROM sqlite_master m JOIN pragma_table_info(m.name) p"
                         " WHERE m.type = 'table' AND p.name LIKE '%media\\_id' ESCAPE '\\'")
    unknown = media_unknown(columns, *registry)
    rows = None
    if not unknown and db.execute("PRAGMA user_version").fetchone()[0] <= version:
        candidates = db.execute(selection, (now() - age, limit))
        queued, ids, rows = media_orphan_batch(candidates, saving, now)
        db.executemany(_QUEUE, queued)
        db.executemany("DELETE FROM media WHERE id = ?", ids)
    stats = {"at": now(), "found": None if rows is None else len(rows)}
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('orphans', ?)", (json_encode(stats),))
    return rows, len(unknown)


def media_detach(db, uid, mid, attempt, referenced, now):
    row = db.execute("SELECT id, rel_path FROM media WHERE id = ? AND user_id = ?", (mid, uid)).fetchone()
    if row is None:
        return None
    if attempt is not None:
        db.execute("DELETE FROM videos WHERE id=? AND user_id=? AND gateway_id IS NULL"
                   " AND state IN ('queued','in_progress')", (attempt, uid))
        if referenced(uid, mid):
            return None
    rows = [(row["id"], row["rel_path"])]
    media_queue_files(db, uid, rows, now)
    db.execute("DELETE FROM media WHERE id = ? AND user_id = ?", (mid, uid))
    return rows


def media_archive_selection(db, uid, ids):
    return media_archive_rows(db.execute(*media_selected(uid, ids)), ids)


def studio_file_rows(db, template, order, uid, limit, filters):
    mid, after, section, project = filters
    cursor = None
    if after and not mid:
        cursor = db.execute(f"SELECT {order[0]} FROM media m WHERE m.user_id = ? AND m.id = ?", (uid, after)).fetchone()
        if cursor is None:
            return None
    return db.execute(*studio_files_query(template, order, uid, limit, (mid, after, section, project), cursor)).fetchall()


def file_link_quota(db, uid, now, maximum):
    db.execute("DELETE FROM file_links WHERE expires <= ?", (now,))
    active = db.execute("SELECT COUNT(*) FROM file_links WHERE user_id = ? AND revoked IS NULL", (uid,)).fetchone()[0]
    return active < maximum


def file_link_list(db, uid, now):
    db.execute("DELETE FROM file_links WHERE expires <= ?", (now,))
    return db.execute("SELECT l.*, s.name AS server FROM file_links l JOIN mcp_servers s ON s.id = l.server_id"
                      " WHERE l.user_id = ? AND l.revoked IS NULL ORDER BY l.created DESC", (uid,)).fetchall()


def file_link_revocation(db, uid, lid, now):
    done = db.execute("UPDATE file_links SET revoked = ? WHERE id = ? AND user_id = ? AND revoked IS NULL"
                      " AND expires > ?", (now(), lid, uid, now())).rowcount
    return bool(done or db.execute("DELETE FROM project_links WHERE id=? AND user_id=?", (lid, uid)).rowcount)


def file_link_find(db, token, value, now):
    clause = "l.token_hash" if token else "l.id"
    return db.execute(f"SELECT l.* FROM file_links l JOIN users u ON u.id = l.user_id WHERE {clause} = ?"
                      " AND l.content_digest IS NOT NULL AND l.revoked IS NULL AND l.expires > ? AND u.disabled = 0",
                      (value, now)).fetchone()
