"""Подготовка и запись хода модели MCP."""
import auth
import clock
import mcp_sections
import state
import uuid
from studio_native import core as native


async def create_mcp_turn(uid, row, body, request):
    """MCP completion through the ordinary conversation and SSE lifecycle."""
    import chat as core

    sid, model = row["mcp_model_sid"], row["model"]
    item, model_tool = await mcp_sections.check_chat_model(uid, sid, model, attachments=bool(body.attachment_ids))
    limit = await mcp_sections.chat_model_window(uid, sid, model)
    auth.recheck(request)
    receipt, prepared = native.chat_mcp_input(state.DB, uid, row, body, item, model_tool, mcp_sections.chat_controls)
    if receipt is not None:
        return {"replayed": True, **receipt}
    ids = clock.NOW(), uuid.uuid4().hex
    with state.transaction(nested=False):
        options = native.chat_submit_mcp(state.DB, uid, body, item, prepared, limit, ids)
    task = native.chat_mcp_stream(options, prepared, model_tool)
    return core._start_stream(task, task.user_message_id, request)
