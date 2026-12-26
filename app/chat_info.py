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
    projects = (dict(state.DB.execute("SELECT p.id, p.name" + chat_projects.PROJECTS + " WHERE " + chat_projects.VISIBLE
                                     + " AND p.inbox=0", {"uid": uid, "now": now}).fetchall())
                if by == "project" else {})
    rows = state.DB.execute(
            "WITH runs AS (SELECT m.created, m.model, m.usage, m.gen_ms, c.project_id,"
            " ROW_NUMBER() OVER (PARTITION BY coalesce(m.generation_origin, m.id)"
            " ORDER BY m.id IS NOT coalesce(m.generation_origin, m.id), m.created, m.rowid) AS copy"
            " FROM messages m JOIN chats c ON c.id = m.chat_id"
            " WHERE c.user_id = ? AND c.deleted IS NULL AND m.role = 'assistant' AND m.status <> 'streaming'"
            " AND m.created >= ?) SELECT * FROM runs WHERE copy=1", (uid, start))
    out = core.chat_stats(rows, projects, by, zone)
    if budget:
        midnight = datetime.combine(today, time.min, tzinfo=zone).timestamp()
        end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=zone).timestamp()
        today_used = state.DB.execute("SELECT SUM(tokens) FROM chat_daily_usage WHERE user_id = ?"
                                      " AND created >= ? AND created < ?", (uid, midnight, end)).fetchone()[0]
        tokens = state.DB.execute("SELECT chat_token_budget FROM users WHERE id = ?", (uid,)).fetchone()[0]
        out["budget"] = {"tokens": tokens, "used": today_used, "reached": tokens > 0 and (today_used or 0) >= tokens}
    return out


def file_items(uid, row, *, servers=None) -> list[dict]:
    """Вложения выбранных сообщений, медиа диалога и сохранённые файлы результатов MCP."""
    chat_id = row["id"]
    attachments = state.DB.execute(
        "SELECT a.name, a.media_id, md.size, md.mime FROM attachments a JOIN messages m ON m.id = a.message_id"
        " JOIN media md ON md.id = a.media_id AND md.user_id = a.user_id WHERE m.chat_id = ? AND m.unchosen = 0"
        " ORDER BY m.created, m.rowid, a.created, a.rowid", (chat_id,))
    local = state.DB.execute(
        "SELECT name, size, mime, media_id FROM chat_media WHERE chat_id = ? AND deleted IS NULL"
        " ORDER BY created, rowid", (chat_id,))
    messages = state.DB.execute(
            "SELECT id, tools FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0"
            " AND tools IS NOT NULL ORDER BY created, rowid", (chat_id,)).fetchall()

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
    recent = state.DB.execute(
        "SELECT a.name, a.artifact_name, md.id AS mid, md.mime, m.id AS message_id, m.created, m.rowid AS order_id FROM attachments a"
        " JOIN messages m ON m.id = a.message_id JOIN media md ON md.id = a.media_id AND md.user_id = a.user_id"
        " WHERE m.chat_id = ? AND m.role = 'assistant' AND m.unchosen = 0 AND a.user_id = ?"
        " ORDER BY m.created DESC, m.rowid DESC, a.rowid DESC LIMIT ?", (chat_id, uid, CHANGES_LIMIT + 1)).fetchall()
    # Шаги без сохранённых файлов не должны вытеснять старые версии из выборки.
    messages = state.DB.execute(
        "SELECT id, tools, created, rowid FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0"
        " AND instr(tools, '\"local_media\"') > 0 ORDER BY created DESC, rowid DESC LIMIT ?", (chat_id, CHANGES_LIMIT + 1))
    return core.session_versions(recent, messages, CHANGES_LIMIT)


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
        return {"change": None, "revisions": revisions}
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
        return {"change": None, "revisions": revisions}
    if None in texts:
        return {"change": None, "revisions": revisions}
    return {"revisions": revisions, "change": {"path": name, "before": texts[0] if len(texts) == 2 else "",
                       "after": texts[-1], "whole": True}}
