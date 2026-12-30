"""Подготовка и запись хода модели MCP."""
from studio_native import core, execute


async def create_mcp_turn(uid, row, body, request):
    """MCP completion through the ordinary conversation and SSE lifecycle."""
    return await execute(core.chat_create_mcp_turn(uid, row, body, request))
