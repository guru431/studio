"""Компактные статусы всех проектов открытого компьютера, без истории и текстов."""
import asyncio

from fastapi import APIRouter, HTTPException, Request

import bridge
import state
import studio_cli
import project_access
from studio_native import core, execute
from claude_code import ACCESS, ask, open_without_pin

router = APIRouter(prefix="/api/code")
SUMMARY_TIMEOUT = 5


async def session_activity(request: Request, aid: int, data: dict, *, passive: bool = False) -> list:
    """Названия — из каталога моста; непрочитанные отметки живут до просмотра этой учёткой, без часового лимита
    (участнику — завершения в выданных проектах после выдачи)."""
    return await execute(core.workspace_activity(request, aid, data, passive))


async def _timed(seconds, operation):
    async with asyncio.timeout(seconds):
        return await operation


@router.get("/activity")
async def all_activity(request: Request):
    """Сводка для значка раздела: только свои доступные компьютеры, PIN не открываем (компьютер без PIN
    открывается со строкой `open` в истории подключений). Значок опрашивает её из любого раздела — все просьбы
    фоновые и срок PIN компьютера не продлевают."""
    return await execute(core.workspace_all_activity(request, request.state.user.id))
