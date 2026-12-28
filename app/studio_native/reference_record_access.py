"""Видимость записей при блокировке разделов и групповых правилах."""
import json

from .reference_history_queries import lock_expired


def media_scope_query(owner, mid, sources):
    statements = [
        "SELECT j.section FROM mcp_section_files f JOIN mcp_section_jobs j ON j.id = f.job_id"
        " WHERE f.user_id = ?1 AND f.media_id = ?2",
        "SELECT section FROM mcp_gallery_trash WHERE user_id = ?1 AND ?2 IN (media_id, source_media_id)",
    ]
    for table in ("chat_project_files", "project_file_trash"):
        statements.append(f"SELECT source_section FROM {table} WHERE user_id = ?1 AND media_id = ?2"
                          " AND source_section IS NOT NULL")
    args = [owner, mid]
    for section, tables in sources.items():
        parts = []
        for table, columns in tables:
            where = " OR ".join(f"{col} = ?2" for col in columns)
            parts.append(f"EXISTS (SELECT 1 FROM {table} WHERE user_id = ?1 AND ({where}))")
        if parts:
            args.append(section)
            statements.append(f"SELECT ?{len(args)} WHERE " + " OR ".join(parts))
    return " UNION ".join(statements), tuple(args)


def restricted_query(closed, sources):
    queries = [
        "SELECT w.* FROM wanted w JOIN chat_project_files f ON f.user_id = w.uid AND f.media_id = w.mid"
        " WHERE f.source_section IN closed",
        "SELECT w.* FROM wanted w JOIN project_file_trash f ON f.user_id = w.uid AND f.media_id = w.mid"
        " WHERE f.source_section IN closed",
        "SELECT w.* FROM wanted w JOIN mcp_section_files f ON f.user_id = w.uid AND f.media_id = w.mid"
        " JOIN mcp_section_jobs j ON j.id = f.job_id WHERE j.section IN closed",
        "SELECT w.* FROM wanted w JOIN mcp_gallery_trash g ON g.user_id = w.uid"
        " AND w.mid IN (g.media_id, g.source_media_id) WHERE g.section IN closed",
        "SELECT w.* FROM wanted w JOIN locked_scans s ON s.user_id = w.uid AND s.source_media_id = w.mid",
        "SELECT w.* FROM wanted w JOIN scan_pages p ON p.media_id = w.mid AND p.user_id = w.uid"
        " JOIN locked_scans s ON s.id = p.scan_id AND s.user_id = w.uid",
        "SELECT w.* FROM wanted w JOIN chat_share_files f ON f.media_id = w.mid"
        " JOIN chat_shares s ON s.id = f.share_id AND s.user_id = w.uid"
        " WHERE (s.item_kind = 'scans' AND s.item_id IN (SELECT id FROM locked_scans WHERE user_id = w.uid))"
        " OR s.item_kind IN (SELECT value FROM json_each(:item_kinds))"
        " OR (COALESCE(s.item_kind, '') = '' AND CASE WHEN COALESCE(s.chat_id, '') != ''"
        " THEN 'chat' ELSE 'code' END IN closed)",
    ]
    for section in closed:
        for table, columns in sources.get(section, ()):
            keys = ", ".join(f"r.{col}" for col in columns)
            queries.append(f"SELECT w.* FROM wanted w JOIN {table} r ON r.user_id = w.uid AND w.mid IN ({keys})")
    return (
        "WITH wanted(uid, mid) AS (SELECT value ->> 0, value ->> 1 FROM json_each(:assets)),"
        " closed(section) AS (SELECT value FROM json_each(:closed)), locked_scans AS ("
        " SELECT s.id, s.user_id, s.source_media_id FROM scans s WHERE s.user_id IN (SELECT uid FROM wanted)"
        " AND ('ocr' IN closed OR ('chat' IN closed AND s.origin = 'chat')"
        " OR ('translate' IN closed AND EXISTS (SELECT 1 FROM translations t"
        " WHERE t.user_id = s.user_id AND t.scan_id = s.id)))) "
        + " UNION ".join(queries))


def stream_session(row, uid, now, grace, sections):
    if not row or row["user_id"] != uid or row["disabled"] or row["expires"] <= now:
        return False
    if not lock_expired(row, now, grace):
        return True
    if sections is None:
        return False
    selected = json.loads(row["screen_lock_sections"])
    return not any("*" in selected or name == "security" or name in selected for name in sections)


def section_protected(row, name):
    selected = json.loads(row["screen_lock_sections"])
    return "*" in selected or name == "security" or name in selected


def section_rows(owner, section, shared, clause, args):
    scope = "(user_id IS ? OR user_id IS NULL)" if shared else "user_id IS ?"
    return (f"SELECT connection_id, models FROM section_links WHERE {scope} AND section = ?"
            f" AND {clause} ORDER BY user_id IS NULL, created, rowid", (owner, section, *args))


def connection_rows(cols, owner, single, cid, own, clause, args):
    if single:
        scope = "user_id IS ?" if own else "(user_id IS ? OR user_id IS NULL)"
        return f"SELECT {cols} FROM connections WHERE id = ? AND {scope}{clause}", (cid, owner, *args)
    return (f"SELECT {cols} FROM connections WHERE (user_id IS ? OR user_id IS NULL){clause}"
            " ORDER BY user_id IS NULL, id", (owner, *args))


def event_page(owner, maximum, before, agent):
    if agent is None:
        table, cols = "security_events", "detail, device, session, ip, count, first"
        where, args = ("", ()) if before is None else (" AND id < ?", (before,))
    else:
        table, cols = "agent_events", "agent_id, agent_name, device, ip"
        where, args = agent
    return (f"SELECT id, created, kind, {cols} FROM {table} WHERE user_id = ?{where} ORDER BY id DESC LIMIT ?",
            (owner, *args, maximum))


def event_prune(owner, noisy, maximum):
    marks = ", ".join("?" * len(noisy))
    args = (owner, *sorted(noisy))
    return (f"DELETE FROM security_events WHERE user_id = ? AND kind IN ({marks}) AND id <= (SELECT id"
            f" FROM security_events WHERE user_id = ? AND kind IN ({marks}) ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (*args, *args, maximum))
