"""Общие условия выдачи материалов MCP и выборки всех видов прикреплённых файлов."""
from .reference_source_policy import protected_media_sql


def protected_api_model(conn, outside):
    return conn is not None and not (conn.cleaner or conn.routed or outside(conn))


def protected_mcp_model(item, outside):
    return item is not None and (bool(item["protected"]) or not outside(item["url"]))


def protected_file_queries():
    sections = protected_media_sql({
        "transcripts": ("source_media_id", "listen_media_id", "result_media_id"),
        "scans": ("source_media_id",),
        "speeches": ("media_id", "previous_media_id"),
        "translations": ("source_media_id",),
    })
    attached = """
    SELECT a.media_id, c.user_id, c.project_id, c.protected_used, c.deleted
      FROM attachments a JOIN messages msg ON msg.id = a.message_id
      JOIN chats c ON c.id = msg.chat_id AND a.user_id = c.user_id
    UNION ALL
    SELECT cm.media_id, c.user_id, c.project_id, c.protected_used, COALESCE(c.deleted, cm.deleted)
      FROM chat_media cm JOIN chats c ON c.id = cm.chat_id AND cm.user_id = c.user_id
"""
    protected = """
    SELECT media_id, user_id FROM protected_chat_media
    UNION ALL
    SELECT media_id, user_id FROM (
""" + attached + """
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
""" + sections
    return sections, attached, protected


def protected_require_delivery(uid, trusted, ids, check, error):
    if not trusted and check(uid, ids):
        raise error(409, {"code": "protected", "message": "Нельзя отправить защищённый файл внешней модели"})
