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
import json
import re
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

CHANGES_LIMIT = 250
DIFF_BYTES = 192 * 1024
SUFFIXED_VERSION = re.compile(r" \((?:[2-9]|[1-9][0-9]+)\)(?=\.[^.]+$|$)")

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


def _url(media_id: str, mime: str) -> str:
    """Картинку страница открывает окном — ссылка без скачивания; остальное — скачать с именем файла."""
    return f"/api/media/{media_id}" + ("" if mime.startswith("image/") else "?download=1")


def _add(total: "int | None", value) -> "int | None":
    return total if not isinstance(value, int) else (total or 0) + value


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
    groups: dict[tuple[str, str], dict] = {}
    for row in state.DB.execute(
            "WITH runs AS (SELECT m.created, m.model, m.usage, m.gen_ms, c.project_id,"
            " ROW_NUMBER() OVER (PARTITION BY coalesce(m.generation_origin, m.id)"
            " ORDER BY m.id IS NOT coalesce(m.generation_origin, m.id), m.created, m.rowid) AS copy"
            " FROM messages m JOIN chats c ON c.id = m.chat_id"
            " WHERE c.user_id = ? AND c.deleted IS NULL AND m.role = 'assistant' AND m.status <> 'streaming'"
            " AND m.created >= ?) SELECT * FROM runs WHERE copy=1", (uid, start)):
        date = datetime.fromtimestamp(row["created"], zone).date()
        day = date.isoformat()
        model = row["model"] or ""
        project_id = row["project_id"] if row["project_id"] in projects else ""
        label = {"project": projects.get(project_id, "")} if by == "project" else {"model": model}
        group = groups.setdefault((day, project_id if by == "project" else model), {
            "date": day, **label, "answers": 0, "in": None, "out": None, "gen_ms": None})
        usage = json.loads(row["usage"]) if row["usage"] else {}
        group["answers"] += 1
        group["in"] = _add(group["in"], usage.get("in"))
        group["out"] = _add(group["out"], usage.get("out"))
        group["gen_ms"] = _add(group["gen_ms"], row["gen_ms"])
    ordered = sorted(groups.values(), key=lambda g: g[by])
    ordered.sort(key=lambda g: g["date"], reverse=True)
    out = {"days": ordered}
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
    items = [{"kind": "attachment", "name": a["name"], "size": a["size"], "mime": a["mime"],
              "url": _url(a["media_id"], a["mime"])} for a in state.DB.execute(
        "SELECT a.name, a.media_id, md.size, md.mime FROM attachments a JOIN messages m ON m.id = a.message_id"
        " JOIN media md ON md.id = a.media_id AND md.user_id = a.user_id WHERE m.chat_id = ? AND m.unchosen = 0"
        " ORDER BY m.created, m.rowid, a.created, a.rowid", (chat_id,))]
    items += [{"kind": "media", "name": m["name"], "size": m["size"], "mime": m["mime"],
               "url": _url(m["media_id"], m["mime"])} for m in state.DB.execute(
        "SELECT name, size, mime, media_id FROM chat_media WHERE chat_id = ? AND deleted IS NULL"
        " ORDER BY created, rowid", (chat_id,))]
    for message in state.DB.execute(
            "SELECT id, tools FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0"
            " AND tools IS NOT NULL ORDER BY created, rowid", (chat_id,)).fetchall():
        for i, step in enumerate(json.loads(message["tools"] or "[]")):
            if not isinstance(step, dict):
                continue
            if servers is None:
                servers = mcp_files.chat_result_servers(uid, row)
            found = mcp_files.chat_result(uid, row, step, servers=servers).get("files")
            for n, entry in enumerate(found if isinstance(found, list) else []):
                if isinstance(entry, dict):
                    items.append({"kind": "result", "name": entry.get("name", ""), "size": None,
                                  "mime": entry.get("mime", ""),
                                  "url": f"/api/chats/{chat_id}/messages/{message['id']}/files/{i}/{n}"})
    return items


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
    events = [dict(item) for item in reversed(recent[:CHANGES_LIMIT])]
    for msg in state.DB.execute("SELECT id, tools, created, rowid FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0"
                                " AND tools IS NOT NULL ORDER BY created DESC, rowid DESC LIMIT ?", (chat_id, CHANGES_LIMIT)):
        for step in json.loads(msg["tools"] or "[]"):
            for item in (step.get("files") or ()) if isinstance(step, dict) else ():
                if isinstance(item, dict) and item.get("local_media") and item.get("name"):
                    events.append({"name": item["name"], "artifact_name": item["name"], "mid": item["local_media"],
                                   "mime": item.get("mime", ""), "created": msg["created"], "order_id": msg["rowid"], "message_id": msg["id"]})
    grouped = {}
    for item in sorted(events, key=lambda event: (event["created"], event["order_id"]))[-CHANGES_LIMIT:]:
        name = item["artifact_name"] or item["name"]
        base = SUFFIXED_VERSION.sub("", name)
        if not item["artifact_name"] and base.casefold() in grouped:
            name = base
        group = grouped.setdefault(name.casefold(), {"name": name, "versions": []})
        if not any(version["mid"] == item["mid"] for version in group["versions"]):
            group["versions"].append(item)
    return list(grouped.values()), len(recent) > CHANGES_LIMIT or len(events) > CHANGES_LIMIT


@router.get("/chats/{chat_id}/changes")
async def file_changes(chat_id: str, request: Request):
    uid = request.state.user.id
    groups, truncated = _session_versions(uid, chat.unprotected(chat._chat_row(uid, chat_id)))
    return {"items": [{"name": group["name"], "media_id": group["versions"][-1]["mid"],
                       "versions": len(group["versions"])} for group in groups], "truncated": truncated}


@router.get("/chats/{chat_id}/changes/{mid}")
async def file_change(chat_id: str, mid: str, request: Request, before: str | None = None, after: str | None = None):
    uid = request.state.user.id
    groups, _ = _session_versions(uid, chat.unprotected(chat._chat_row(uid, chat_id)))
    group = next((group for group in groups if group["versions"][-1]["mid"] == mid), None)
    if group is None:
        raise HTTPException(404, media.GONE)
    versions = group["versions"]
    lookup = {item["mid"]: item for item in versions}
    if (before is not None and before not in lookup) or (after is not None and after not in lookup):
        raise HTTPException(404, media.GONE)
    pair = [lookup[before]] if before is not None else versions[-2:-1]
    pair.append(lookup[after] if after is not None else versions[-1])
    revisions = [{"media_id": item["mid"], "message_id": item["message_id"], "created": item["created"]}
                 for item in versions]
    if not all(item["mime"].startswith("text/") or item["mime"] in ("application/json", "image/svg+xml") for item in pair):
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
    return {"revisions": revisions, "change": {"path": group["name"], "before": texts[0] if len(texts) == 2 else "",
                       "after": texts[-1], "whole": True}}
