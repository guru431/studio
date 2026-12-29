"""MCP provenance checks for model calls, stored records and file exports."""
from fastapi import HTTPException

import cleaner_route
import state
from studio_native import core


def api_model_trusted(conn) -> bool:
    return core.protected_api_model(conn, cleaner_route.is_external)


def mcp_model_trusted(item) -> bool:
    return core.protected_mcp_model(item, cleaner_route.is_external_url)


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


SECTION_MEDIA, ATTACHED_MEDIA, PROTECTED_MEDIA = core.protected_file_queries()


def media_is_protected(author, mid):
    return core.protected_medium(state.DB, PROTECTED_MEDIA, author, mid)


def any_protected_media(uid, ids):
    return core.protected_media_batch(state.DB, PROTECTED_MEDIA, uid, ids)


def require_media(uid, trusted, *ids):
    core.protected_require_delivery(uid, trusted, ids, any_protected_media, HTTPException)
