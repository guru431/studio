"""«Справка» (#/help): руководство Studio (docs/guide.ru.md) и руководства MCP-серверов учётки — ресурсы MCP
`text/markdown` с `annotations.audience`, где есть `user` (docs/architecture/mcp-contracts.md#руководство).

Текст отдаётся Markdown: страница рисует его тем же безопасным рендером, что ответы чата (HTML — текстом).
Относительные ссылки репозитория и якоря становятся простым текстом: на сайте их адресов нет, а якорь сменил бы
раздел страницы. Ресурс читается, только если сервер сам перечислил его как руководство для пользователя.
"""

import asyncio
from functools import lru_cache
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import mcp_client as mcp
import mcp_sources
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/help")

GUIDE = Path(__file__).resolve().parent.parent / "docs" / "guide.ru.md"
TOPIC_GUIDE = Path(__file__).with_name("help-guide.ru.md")
MIME = "text/markdown"
NAME_MAX = 160
NOT_FOUND = "Руководство не найдено"


def plain_links(text: str) -> str:
    return core.guide_text(text, False)


def studio_text(text: str) -> str:
    """Руководство без вступления до первого заголовка `## `, локальные ссылки — простым текстом."""
    return core.guide_text(text, True)


headings = core.guide_headings


@lru_cache(maxsize=1)
def _guide(_stamp) -> str:
    return studio_text(GUIDE.read_text(encoding="utf-8"))


def guide() -> str:
    """Текст руководства Studio (кэш до смены файла); нет файла — 404."""
    try:
        return _guide(GUIDE.stat().st_mtime_ns)
    except OSError:
        raise mcp.refused(NOT_FOUND, "not_found", 404) from None


@lru_cache(maxsize=2)
def _topics(_stamp, path) -> list[dict]:
    """Короткие статьи приложения. Идентификатор темы в заголовке задаёт постоянный адрес статьи."""
    return core.guide_topics(path.read_text(encoding="utf-8"))


async def guides(session) -> list[dict]:
    """Руководства сервера для пользователя: [{uri, name}]; сервер без возможности `resources` — пусто."""
    async with asyncio.timeout(mcp_sources.LIST_SEC):
        return await execute(core.help_resources(session))


@router.get("")
async def index(request: Request):
    """Разделы руководства Studio и руководства включённых серверов MCP учётки."""
    return await execute(core.help_index(request.state.user.id))


@router.get("/studio")
async def studio_guide():
    return {"markdown": guide()}


@router.get("/topics")
async def topics(lang: str = "ru"):
    return core.help_topics(lang)


class ServerGuideIn(BaseModel):
    sid: int
    uri: str = Field(min_length=1, max_length=mcp.RESOURCE_URI_MAX)


@router.post("/server")
async def server_guide(body: ServerGuideIn, request: Request):
    """Текст руководства сервера: только ресурс, который сервер перечислил как руководство для пользователя."""
    return await execute(core.help_read_resource(request.state.user.id, body))
