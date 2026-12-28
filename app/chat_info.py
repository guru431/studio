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
import asyncio
from datetime import datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

import chat
import chat_projects
import clock
import lock_policy
import mcp_files
import media
import operations
import state
from studio_native import core

CHANGES_LIMIT = 250
DIFF_BYTES = 192 * 1024

router = APIRouter(prefix="/api")

STATS_DAYS = 31        # дней «Статистики» (спека, «Числа»)


class TokenBudget(BaseModel):
    tokens: int = Field(ge=0, le=1_000_000_000, strict=True)


@router.put("/chats/stats/budget")
async def set_budget(body: TokenBudget, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    state.DB.execute("UPDATE users SET chat_token_budget = ? WHERE id = ?", (body.tokens, uid))
    return {"tokens": body.tokens}


@router.get("/chats/stats")
async def stats(request: Request, days: int = Query(STATS_DAYS, ge=1, le=STATS_DAYS),
                by: Literal["model", "project"] = "model", budget: bool = False):
    """`{days: [{date, model, answers, in, out, gen_ms}]}` — новые дни сверху, внутри дня — по модели; `null` — ни у
    одного ответа группы числа нет. Окно — с полуночи дня «сегодня − (days − 1)» в поясе учётки."""
    uid = request.state.user.id
    zone = media.user_zone(uid)
    now = clock.NOW()
    today = datetime.fromtimestamp(now, zone).date()
    start = datetime.combine(today - timedelta(days=days - 1), time.min, tzinfo=zone).timestamp()
    names, runs = core.dialog_stats_queries(uid, by, now, start, chat_projects.PROJECTS, chat_projects.VISIBLE)
    projects = dict(state.DB.execute(*names)) if names else {}
    out = core.chat_stats(state.DB.execute(*runs), projects, by, zone)
    if budget:
        midnight = datetime.combine(today, time.min, tzinfo=zone).timestamp()
        end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=zone).timestamp()
        tokens, today_used = state.DB.execute(*core.dialog_budget_query(uid, midnight, end)).fetchone()
        out["budget"] = core.usage_budget(tokens, today_used)
    return out


def file_items(uid, row, *, servers=None) -> list[dict]:
    """Вложения выбранных сообщений, медиа диалога и сохранённые файлы результатов MCP."""
    chat_id = row["id"]
    attached, stored, steps = core.dialog_file_queries(chat_id)
    attachments = state.DB.execute(*attached)
    local = state.DB.execute(*stored)
    messages = state.DB.execute(*steps).fetchall()

    def resolve(step):
        nonlocal servers
        if servers is None:
            servers = mcp_files.chat_result_servers(uid, row)
        return mcp_files.chat_result(uid, row, step, servers=servers).get("files")

    return core.dialog_files(attachments, local, chat_id, messages, resolve)


@router.get("/chats/{chat_id}/files")
async def files(chat_id: str, request: Request):
    """`{items: [{kind, name, size, mime, url}]}`; `size` у файла результата MCP — null."""
    uid = request.state.user.id
    return {"items": file_items(uid, chat._chat_row(uid, chat_id))}


def _session_versions(uid, row):
    chat_id = row["id"]
    # Шаги без сохранённых файлов не должны вытеснять старые версии из выборки.
    recent, messages = core.dialog_version_queries(chat_id, uid, CHANGES_LIMIT)
    return core.session_versions(state.DB.execute(*recent).fetchall(), state.DB.execute(*messages), CHANGES_LIMIT)


@router.get("/chats/{chat_id}/changes")
async def file_changes(chat_id: str, request: Request):
    uid = request.state.user.id
    groups, truncated = _session_versions(uid, chat.unprotected(chat._chat_row(uid, chat_id)))
    return core.version_list(groups, truncated)


@router.get("/chats/{chat_id}/changes/{mid}")
async def file_change(chat_id: str, mid: str, request: Request, before: str | None = None, after: str | None = None):
    uid = request.state.user.id
    groups, _ = _session_versions(uid, chat.unprotected(chat._chat_row(uid, chat_id)))
    selected = core.version_pair(groups, mid, before, after)
    if selected is None:
        raise HTTPException(404, media.GONE)
    name, revisions, pair = selected
    if not pair:
        return core.dialog_diff(name, revisions, None)
    paths = []
    for item in pair:
        lock_policy.require_media(uid, item["mid"])
        paths.append(media.path(uid, item["mid"]))

    def source(path):
        with path.open("rb") as file:
            chunk = file.read(DIFF_BYTES + 1)
        if len(chunk) > DIFF_BYTES:
            return None
        return chunk.decode("utf-8-sig")

    try:
        texts = await asyncio.to_thread(lambda: [source(path) for path in paths])
    except (OSError, UnicodeDecodeError):
        texts = None
    return core.dialog_diff(name, revisions, texts)
