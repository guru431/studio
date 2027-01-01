"""Сведения «Чата» для строки состояния (спека 2026-11-25-studio-skills-status-local-models, п. 14 и 15).

- `GET /api/chats/stats?days=N` — «Статистика» учётки: ответы, токены ввода и вывода (`messages.usage`) и время
  генерации (`messages.gen_ms`) по дням пояса учётки (`users.timezone`) и моделям за N дней (1–STATS_DAYS) — по
  сохранённой истории своих диалогов не из корзины; невыбранные варианты ответов входят, идущие ответы — нет.
- `GET /api/chats/{chat_id}/files` — «Файлы диалога»: вложения выбранных сообщений, медиа диалога (`chat_media` не
  из корзины) и файлы результатов MCP выбранных ответов одним списком со ссылками на прежние маршруты
  (`/api/media/{id}`, `…/messages/{mid}/files/{step}/{n}`): их проверки — владелец, блокировка раздела, сервер и
  его ключ — действуют как прежде.

Только своё: чужой диалог — 404 (`chat._chat_row`), статистика — по `chats.user_id` сессии; администратор чужого не
видит. В журнал не пишет.
"""
from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from studio_native import core, execute

CHANGES_LIMIT = 250
DIFF_BYTES = 192 * 1024

router = APIRouter(prefix="/api")

STATS_DAYS = 31        # дней «Статистики» (спека, «Числа»)


class TokenBudget(BaseModel):
    tokens: int = Field(ge=0, le=1_000_000_000, strict=True)


@router.put("/chats/stats/budget")
async def set_budget(body: TokenBudget, request: Request):
    return core.chat_set_budget(request, body)


@router.get("/chats/stats")
async def stats(request: Request, days: int = Query(STATS_DAYS, ge=1, le=STATS_DAYS),
                by: Literal["model", "project"] = "model", budget: bool = False):
    """`{days: [{date, model, answers, in, out, gen_ms}]}` — новые дни сверху, внутри дня — по модели; `null` — ни у
    одного ответа группы числа нет. Окно — с полуночи дня «сегодня − (days − 1)» в поясе учётки."""
    return core.chat_usage_period(request.state.user.id, days, by, budget)


# Вложения выбранных сообщений, медиа диалога и сохранённые файлы результатов MCP.
file_items = core.chat_file_items


@router.get("/chats/{chat_id}/files")
async def files(chat_id: str, request: Request):
    """`{items: [{kind, name, size, mime, url}]}`; `size` у файла результата MCP — null."""
    return core.chat_files_view(request, chat_id, False)


# Шаги без сохранённых файлов не должны вытеснять старые версии из выборки.
_session_versions = core.chat_session_versions


@router.get("/chats/{chat_id}/changes")
async def file_changes(chat_id: str, request: Request):
    return core.chat_files_view(request, chat_id, True)


@router.get("/chats/{chat_id}/changes/{mid}")
async def file_change(chat_id: str, mid: str, request: Request, before: str | None = None, after: str | None = None):
    return await execute(core.chat_file_change(request.state.user.id, chat_id, mid, before, after))
