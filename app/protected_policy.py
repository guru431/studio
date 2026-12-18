"""MCP provenance checks for model calls, stored records and file exports."""
import json

import cleaner_route
import state


def api_model_trusted(conn) -> bool:
    return conn is not None and not (conn.cleaner or conn.routed or cleaner_route.is_external(conn))


def mcp_model_trusted(item) -> bool:
    return item is not None and (bool(item["protected"]) or not cleaner_route.is_external_url(item["url"]))


def dialog(uid: int, identifier: str, *, message_id=False) -> bool:
    match = "(id = ? OR id = (SELECT chat_id FROM messages WHERE id = ?))" if message_id else "id = ?"
    parameters = (identifier, identifier) if message_id else (identifier,)
    return state.DB.execute(f"SELECT 1 FROM chats WHERE user_id = ? AND {match} AND protected_used = 1",
                            (uid, *parameters)).fetchone() is not None


def protect_dialogs(sid: int | None = None) -> None:
    """Protect dialogs for a reclassified server and legacy calls whose server cannot be established."""
    if sid is None and state.DB.execute("SELECT 1 FROM mcp_servers WHERE protected LIMIT 1").fetchone() is None:
        return
    state.DB.execute(
        "UPDATE chats SET protected_used = 1, web = 0 WHERE protected_used = 0 AND (mcp_model_sid = ? OR id IN ("
        "SELECT messages.chat_id FROM messages, json_each(CASE WHEN json_valid(messages.tools) THEN messages.tools END) step"
        " WHERE step.type = 'object' AND json_extract(step.value, '$.kind') = 'mcp'"
        " AND (json_extract(step.value, '$.sid') = ? OR (json_type(step.value, '$.sid') IS NULL"
        " AND json_type(step.value, '$.tool') = 'text'))))",
        (sid, sid))


def source_sql(column: str) -> str:
    """Boolean expression for a stored MCP JSON source. SQL names always come from the caller's code."""
    sid = f"json_extract({column}, '$.server_id')"
    return (f"(CASE WHEN {column} IS NULL THEN 0 WHEN NOT json_valid({column}) THEN 1"
            f" WHEN json_type({column}) <> 'object' THEN 1"
            f" WHEN COALESCE(json_extract({column}, '$.protected'), 0) THEN 1"
            f" WHEN json_type({column}, '$.server_id') = 'integer' AND {sid} > 0"
            " THEN NOT EXISTS (SELECT 1 FROM mcp_servers AS policy_server"
            f" WHERE policy_server.id = {sid} AND NOT policy_server.protected) ELSE 1 END)")


def source(raw: str | None) -> bool:
    return raw is not None and bool(state.DB.execute(
        f"SELECT {source_sql('mcp_source')} FROM (SELECT ? AS mcp_source)", (raw,)).fetchone()[0])


def record_sql(table: str) -> str:
    own_source = source_sql(f"{table}.mcp_source")
    if table != "translations":
        return own_source
    return (f"({own_source} OR EXISTS (SELECT 1 FROM mcp_section_jobs j LEFT JOIN mcp_servers s ON s.id = j.server_id"
            " WHERE j.section = 'translate' AND j.user_id = translations.user_id AND j.id = translations.id"
            " AND json_extract(j.result, '$.translation_id') = translations.id AND (s.id IS NULL OR s.protected))"
            " OR EXISTS (SELECT 1 FROM scans WHERE scans.id = translations.scan_id"
            f" AND scans.user_id = translations.user_id AND {source_sql('scans.mcp_source')}))")


def record(table: str, uid: int, record_id: str) -> bool:
    return state.DB.execute(f"SELECT 1 FROM {table} WHERE user_id = ? AND id = ? AND {record_sql(table)}",
                            (uid, record_id)).fetchone() is not None


_MEDIA_REFS = {
    "transcripts": ("source_media_id", "listen_media_id", "result_media_id"),
    "scans": ("source_media_id",),
    "speeches": ("media_id", "previous_media_id"),
    "translations": ("source_media_id",),
}
SECTION_MEDIA = " UNION ALL ".join([
    *(f"SELECT {column} AS media_id, user_id FROM {table} WHERE {record_sql(table)}"
      for table, columns in _MEDIA_REFS.items() for column in columns),
    "SELECT f.media_id, f.user_id FROM transcript_files f JOIN transcripts"
    f" ON transcripts.id = f.transcript_id AND transcripts.user_id = f.user_id WHERE {record_sql('transcripts')}",
    "SELECT p.media_id, p.user_id FROM scan_pages p JOIN scans"
    f" ON scans.id = p.scan_id AND scans.user_id = p.user_id WHERE {record_sql('scans')}",
])


ATTACHED_MEDIA = """
    SELECT a.media_id, c.user_id, c.project_id, c.protected_used, c.deleted
      FROM attachments a JOIN messages msg ON msg.id = a.message_id
      JOIN chats c ON c.id = msg.chat_id AND a.user_id = c.user_id
    UNION ALL
    SELECT cm.media_id, c.user_id, c.project_id, c.protected_used, COALESCE(c.deleted, cm.deleted)
      FROM chat_media cm JOIN chats c ON c.id = cm.chat_id AND cm.user_id = c.user_id
"""


# Источник MCP проверяется по текущему флагу, даже для файлов, добавленных раньше.
PROTECTED_MEDIA = """
    SELECT media_id, user_id FROM protected_chat_media
    UNION ALL
    SELECT media_id, user_id FROM (
""" + ATTACHED_MEDIA + """
    ) WHERE protected_used = 1
    UNION ALL
    SELECT f.media_id, f.user_id FROM mcp_section_files f
      JOIN mcp_section_jobs j ON j.id = f.job_id AND j.user_id = f.user_id
      LEFT JOIN mcp_servers s ON s.id = j.server_id
      WHERE COALESCE(s.protected, 1) = 1
    UNION ALL
    SELECT f.media_id, f.user_id FROM chat_project_files f
      JOIN chat_project_mcp_sources source ON source.file_id = f.id
      LEFT JOIN mcp_servers s ON s.id = source.server_id
      WHERE COALESCE(s.protected, 1) = 1
    UNION ALL
SELECT f.media_id, f.user_id FROM project_file_trash f JOIN json_each(f.sources) source
LEFT JOIN mcp_servers s ON s.id = source.value WHERE COALESCE(s.protected, 1) = 1
UNION ALL
""" + SECTION_MEDIA



def media_is_protected(author, mid):
    return mid is not None and state.DB.execute(
        "SELECT 1 FROM (" + PROTECTED_MEDIA + ") WHERE media_id = ? AND user_id = ? LIMIT 1",
        (mid, author)).fetchone() is not None


def any_protected_media(uid, ids):
    if len(ids) == 1:
        return media_is_protected(uid, ids[0])
    return bool(ids) and state.DB.execute(
        "SELECT 1 FROM (" + PROTECTED_MEDIA + ") WHERE user_id=?"
        " AND media_id IN (SELECT value FROM json_each(?)) LIMIT 1", (uid, json.dumps(ids))).fetchone() is not None


def require_media(uid, trusted, *ids):
    if not trusted and any_protected_media(uid, ids):
        from fastapi import HTTPException
        raise HTTPException(409, {"code": "protected", "message": "Нельзя отправить защищённый файл внешней модели"})
