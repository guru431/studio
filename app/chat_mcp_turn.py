"""Подготовка и запись хода модели MCP."""
import mcp_sections
import state
from studio_native import core


async def create_mcp_turn(uid, row, body, request):
    """MCP completion through the ordinary conversation and SSE lifecycle."""
    sid, model = row["mcp_model_sid"], row["model"]
    item, model_tool = await mcp_sections.check_chat_model(uid, sid, model, attachments=bool(body.attachment_ids))
    limit = await mcp_sections.chat_model_window(uid, sid, model)
    return core.chat_mcp_post(state.DB, request, row, body, item, model_tool, limit)
