"""MCP provenance checks for model calls, stored records and file exports."""
import cleaner_route
import state
from studio_native import core


def api_model_trusted(conn) -> bool:
    return conn is not None and not (conn.cleaner or conn.routed or cleaner_route.is_external(conn))


def mcp_model_trusted(item) -> bool:
    return item is not None and (bool(item["protected"]) or not cleaner_route.is_external_url(item["url"]))


def dialog(uid: int, identifier: str, *, message_id=False) -> bool:
    return core.protected_dialog(state.DB, uid, identifier, message_id)


def protect_dialogs(sid: int | None = None) -> None:
    """Protect dialogs for a reclassified server and legacy calls whose server cannot be established."""
    core.protected_mark(state.DB, sid)


source_sql = core.protected_source_sql


def source(raw: str | None) -> bool:
    return core.protected_source(state.DB, raw)


record_sql = core.protected_record_sql


def record(table: str, uid: int, record_id: str) -> bool:
    return core.protected_record(state.DB, table, uid, record_id)


_MEDIA_REFS = {
    "transcripts": ("source_media_id", "listen_media_id", "result_media_id"),
    "scans": ("source_media_id",),
    "speeches": ("media_id", "previous_media_id"),
    "translations": ("source_media_id",),
}
SECTION_MEDIA = core.protected_media_sql(_MEDIA_REFS)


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
    return core.protected_medium(state.DB, PROTECTED_MEDIA, author, mid)


def any_protected_media(uid, ids):
    return core.protected_media_batch(state.DB, PROTECTED_MEDIA, uid, ids)


def require_media(uid, trusted, *ids):
    if not trusted and any_protected_media(uid, ids):
        from fastapi import HTTPException
        raise HTTPException(409, {"code": "protected", "message": "Нельзя отправить защищённый файл внешней модели"})
