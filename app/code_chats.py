"""Сессии помощников проекта, история, ходы и очередь ввода."""
from pydantic import BaseModel
import asyncio
import auth
import base64
import bridge
import clock
import code_attention
import code_transport
import hashlib
import json
import operations
import project_access
import re
import state
import studio_cli
import uuid
from code_transport import (
    ACCESS, BAD_BODY, DiscoveryQuery, PID_RE, SEARCH_WAIT, SSE_HEADERS, _Watch, _event, _first, _idle,
    _prior, _refuse, _relay, _repeated, _time, _turn_back, _unsent, _warn, _watched, _window,
    agent_access, chat_engine, check_chat, check_pid, log, open_without_pin, own_agent,
    require_capability, require_engine, require_engine_feature,
)
from collections import deque
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import Field, field_validator, model_validator
from typing import Any, Literal

router = APIRouter()


TEXT_MAX = 100_000

IMAGES_MAX = 30 * 1024 * 1024
TURN_BODY_MAX = 44 * 1024 * 1024  # base64 30 МиБ + текст и JSON, в пределах кадра 48 МиБ

HISTORY_PAGE = 30
HISTORY_TAIL = 12

TITLE_MAX = 200                  # знаков своего названия сессии (`sessions.TITLE_MAX` моста)

NEW_CHATS_PER_MIN = 10           # «Новых чатов» на компьютер за минуту (строки code_chats и события session_start)

ANSWER_MAX = 2000                # знаков в словах отказа и в каждом вопросе и ответе

ANSWERS_MAX = 20                 # пар «вопрос → ответ»
NO_TEXT = "задание пустое или длиннее 100 000 знаков"
TOO_MANY = "слишком много новых чатов — подождите минуту"
#: компьютер → отметки времени его «Новых чатов» за последнюю минуту (память процесса)
NEW_CHATS: dict[int, deque] = {}
NO_MODEL = "такой модели нет на компьютере"
NO_EFFORT = "такого усилия нет на компьютере"


class ChatState(BaseModel):
    state: Literal["open", "closed"]


class ChatTitle(BaseModel):
    title: str = Field(min_length=1, max_length=TITLE_MAX, pattern=r"^[^\x00-\x1f]*$")


class ChatSeen(BaseModel):
    attention: str = Field(pattern=r"^[0-9a-f]{32}$")


class ChatMark(ChatSeen):
    chat: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class ProjectSeen(BaseModel):
    """«Отметить прочитанными» проекта: ревизии, которые видел владелец (не «все в проекте»: позднее завершение
    остаётся непрочитанным)."""
    items: list[ChatMark] = Field(min_length=1, max_length=200)


class ForkPoint(BaseModel):
    message_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")


class MessagePoint(BaseModel):
    message_id: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")


class SubagentId(BaseModel):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class TurnImage(BaseModel):
    mime: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data: str = Field(max_length=(code_transport.IMAGE_MAX + 2) // 3 * 4)


class TurnAttachment(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    mime: str = Field(default="application/octet-stream", max_length=200,
                      pattern=r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")
    data: str = Field(max_length=(code_transport.IMAGE_MAX + 2) // 3 * 4)


class ChatSettings(BaseModel):
    android_mode: Literal["observe", "confirm", "auto", "system"] | None = None
    model: str | None = Field(None, max_length=310)
    effort: str | None = Field(None, max_length=64)
    agent_mode: str | None = Field(None, min_length=1, max_length=100, pattern=r'^[^\x00-\x1f]+$')
    additional_directories: list[str] | None = Field(None, max_length=8)
    access: Literal["default", "auto", "acceptEdits", "plan", "bypassPermissions", "dontAsk",
                    "read-only", "workspace-write", "danger-full-access"] | None = None


class Turn(ChatSettings):
    text: str                    # пусто и длина — своим 422 `text` (слова для человека), не общим FastAPI
    images: list[TurnImage] = Field(default_factory=list, max_length=bridge.LIMITS_MAX["images"])
    attachments: list[TurnAttachment] = Field(default_factory=list, max_length=bridge.LIMITS_MAX["attachments"])
    mode: Literal["steer", "queue"] = "steer"
    request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{16,64}$")   # квитанция отправки (RECEIPTS)
    replace_message_id: str | None = Field(None, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")


def _turn_images(images: list[TurnImage]) -> list[dict]:
    total = 0
    for image in images:
        try:
            raw = base64.b64decode(image.data, validate=True)
        except ValueError:
            raise _refuse(422, "invalid", "изображение не читается") from None
        total += len(raw)
        if not raw:
            raise _refuse(422, "invalid", "изображение пустое")
        if len(raw) > code_transport.IMAGE_MAX or total > IMAGES_MAX:
            raise _refuse(413, "too_large", "изображения больше предела: 10 МиБ на файл, 30 МиБ всего")
    return [image.model_dump() for image in images]


def _turn_counts(link, images: int, attachments: int) -> None:
    """Число вложений хода — по пределам моста (`bridge.turn_limits`); без канала — `bridge.LIMITS_MAX`, и `ask`
    скажет `offline`. Отказ — до моста, словами с действующим числом."""
    counts = bridge.turn_limits(link.hello) if link is not None else bridge.LIMITS_MAX
    if images > counts["images"]:
        raise _refuse(422, "invalid", f"можно прикрепить до {counts['images']} изображений")
    if images + attachments > counts["attachments"]:
        raise _refuse(422, "invalid", f"можно прикрепить до {counts['attachments']} файлов")


def _turn_attachments(items: list[TurnAttachment], images: list[dict]) -> list[dict]:
    # Изображения уже проверены _turn_images; размер вычисляется без повторного декодирования.
    total = sum(len(image['data']) // 4 * 3 - image['data'][-2:].count('=') for image in images)
    result = []
    for item in items:
        name = item.name.replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(c for c in name if c.isprintable()).strip(" .")
        if not name:
            raise _refuse(422, "invalid", "нужно имя вложения")
        try:
            raw = base64.b64decode(item.data, validate=True)
        except ValueError:
            raise _refuse(422, "invalid", "вложение не читается") from None
        total += len(raw)
        if len(raw) > code_transport.IMAGE_MAX or total > IMAGES_MAX:
            raise _refuse(413, "too_large", "вложения больше предела: 10 МиБ на файл, 30 МиБ всего")
        result.append({**item.model_dump(), "name": name})
    return result


class Answer(BaseModel):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    decision: Literal["allow", "always", "deny"]
    message: str | None = Field(None, max_length=ANSWER_MAX)
    answers: dict[str, str | list[str]] | None = None

    @field_validator("answers")
    @classmethod
    def _answers(cls, value):
        if value is not None:
            if len(value) > ANSWERS_MAX:
                raise ValueError("answers")
            for key, answer in value.items():
                parts = answer if isinstance(answer, list) else [answer]
                if (len(key) > ANSWER_MAX or len(parts) > 100
                        or sum(map(len, parts)) > ANSWER_MAX):
                    raise ValueError("answers")
        return value

    @model_validator(mode="after")
    def _message_only_with_deny(self):
        if self.message is not None and self.decision != "deny":
            raise ValueError("message")
        return self


@router.post("/agents/{aid}/projects/{pid}/search")
async def chat_search(aid: int, pid: str, body: DiscoveryQuery, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "chat_search")
    data = await code_transport.ask(request, aid, "chat_search", project=pid, query=body.query.strip())
    return {"items": _search_hits(data, single_project=True), "complete": data.get("complete") is True}


def _search_hits(data: dict, *, single_project=False) -> list[dict]:
    """Результаты поиска одного компьютера, не больше 60."""
    items = []
    rows = data.get("items")
    if not isinstance(rows, list):
        return items
    for row in rows[:60]:
        if not isinstance(row, dict) or not isinstance(row.get("chat"), str):
            continue
        engine = row.get("engine", "claude")
        if not isinstance(engine, str) or engine not in ACCESS:
            continue
        if not single_project and (not isinstance(row.get("project"), str) or not PID_RE.fullmatch(row["project"])):
            continue
        try:
            check_chat(row["chat"])
        except HTTPException:
            continue
        snippets = row.get("snippets")
        items.append({"chat": row["chat"], "engine": engine, "title": str(row.get("title", ""))[:200],
                      "snippets": [{"text": str(s.get("text", ""))[:400], "role": s.get("role")}
                                   for s in (snippets[:3] if isinstance(snippets, list) else []) if isinstance(s, dict)
                                   and s.get("role") in ("user", "assistant")]})
        if not single_project:
            items[-1].update(project=row["project"], project_name=str(row.get("project_name", ""))[:255])
    return items


@router.post("/search")
async def search_everywhere(body: DiscoveryQuery, request: Request):
    """Общий поиск Студии, чип «Агенты»: каждому своему компьютеру на связи — одна просьба `chat_search_all`
    (мост 0.47.0) по всем его проектам, параллельно, не дольше `SEARCH_WAIT` с. Компьютер без PIN открывается,
    как значком «В работе»; с PIN — только уже открытый. Находки идут только в ответ: ни в базу, ни в журнал."""
    query = body.query.strip()
    if not query:
        raise _refuse(422, "query", "пустой запрос")
    agents = [dict(r) for r in state.DB.execute("SELECT id, name, user_id, has_pin FROM agents WHERE user_id = ?"
                                                " ORDER BY created, id", (request.state.user.id,))]

    async def one(agent: dict) -> dict:
        out = {"aid": agent["id"], "name": agent["name"], "items": [], "complete": False}
        link = bridge.LINKS.get(agent["id"])
        if link is None:
            return {**out, "state": "offline"}
        if not link.hello.get("chat_search_all"):
            return {**out, "state": "unsupported"}
        try:
            data = await open_without_pin(request, agent, lambda: code_transport.ask(
                request, agent["id"], "chat_search_all", quiet=True, reply_timeout=SEARCH_WAIT, query=query))
        except HTTPException as error:
            code = error.detail.get("code") if isinstance(error.detail, dict) else None
            return {**out, "state": code if code in ("closed", "offline", "timeout", "busy") else "error"}
        return {**out, "state": "ok", "items": _search_hits(data), "complete": data.get("complete") is True}

    found = await asyncio.gather(*(one(agent) for agent in agents))
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    return {"items": found}


def _forkable(aid: int, engine: str) -> None:
    """Ветка чата и подагенты: у OpenCode — с `opencode_features`; у DeepSeek Harness их нет (мост ответил бы
    `unsupported`) — 409 до моста."""
    if engine in ("deepseek", "antigravity", "pi"):
        raise _refuse(409, "unsupported", "Список подагентов недоступен у выбранного помощника")
    if engine == 'opencode':
        require_capability(aid, 'opencode_features')


@router.get("/agents/{aid}/projects/{pid}/chats/{chat}/subagents")
async def subagents(aid: int, pid: str, chat: str, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    require_capability(aid, "subagents")
    _forkable(aid, chat_engine(request, aid, chat))
    return _relay(await code_transport.ask(request, aid, "subagents", project=pid, chat=chat))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/subagent")
async def subagent_history(aid: int, pid: str, chat: str, body: SubagentId, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    require_capability(aid, "subagents")
    _forkable(aid, chat_engine(request, aid, chat))
    return _relay(await code_transport.ask(request, aid, "subagent_history", project=pid, chat=chat, request_id=body.request_id))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/fork")
async def fork_chat(aid: int, pid: str, chat: str, body: ForkPoint, request: Request):
    operations.check(request.state.user.id)
    agent = own_agent(request, aid)
    operations.check(agent["user_id"])
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    require_capability(aid, "chat_fork")
    engine = chat_engine(request, aid, chat)
    if engine in bridge.ENGINE_FEATURES:
        require_engine_feature(aid, engine, "fork_point" if body.message_id else "fork")
    else:
        _forkable(aid, engine)
    now = clock.NOW()
    recent = NEW_CHATS.setdefault(aid, deque())
    while recent and now - recent[0] >= 60:
        recent.popleft()
    if len(recent) >= NEW_CHATS_PER_MIN:
        raise _refuse(429, "too_many", TOO_MANY)
    recent.append(now)
    try:
        data = await code_transport.ask(request, aid, "chat_fork", project=pid, chat=chat, message_id=body.message_id)
        child = data.get("chat")
        if not isinstance(child, str) or child == chat:
            raise _refuse(502, "bridge", "Мост не создал независимый чат")
        check_chat(child)
        operations.check(request.state.user.id)
        operations.check(agent["user_id"])
        state.DB.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine, origin)"
                         " VALUES (?, ?, ?, ?, 'open', ?, ?, ?, 'studio')", (agent["user_id"], aid, pid, child, now, now, engine))
    except BaseException:
        # Резерв занят до await для параллельных просьб; неудачная попытка его возвращает.
        if now in recent:
            recent.remove(now)
        raise
    _event(request, agent, "session_start")
    return {"chat": child, "engine": engine, "draft": str(data.get("draft", ""))[:TEXT_MAX]}


@router.get("/agents/{aid}/projects/{pid}/chats", response_model=dict[str, Any])
async def chats(aid: int, pid: str, request: Request):
    """Сессии машины с отметками студии; открытые строки `code_chats` проекта без сессии на машине (новый чат
    без хода) — тоже, с `empty: true`, закрытые — нет: сессию, что Claude Code вычистил по сроку, список не
    воскрешает «Новым чатом». Открытые, затем закрытые, внутри — новые сверху."""
    agent = own_agent(request, aid)
    check_pid(pid)
    refresh = request.query_params.get("refresh") == "true" or request.headers.get('x-studio-refresh') == 'true'
    data = await code_transport.ask(request, aid, "chats", project=pid, refresh=refresh)
    found = data.get("items")
    complete = isinstance(found, list) and data.get("complete") is not False
    marks = {r["session_id"]: r for r in state.DB.execute(
        "SELECT project, session_id, state, created, updated, engine, origin, new_draft FROM code_chats"
        " WHERE agent_id = ? AND user_id = ? AND project = ?",
        (aid, agent["user_id"], pid))}
    include_studio = studio_cli.available(request.state.user.id, agent["user_id"])
    items, seen, drafts = [], set(), []
    for i in (found if isinstance(found, list) else []):
        # чат не UUID страница не откроет (422 на каждом маршруте), а кусок пути лёг бы в адрес её запроса
        if (not isinstance(i, dict) or not isinstance(i.get("chat"), str) or not bridge.UUID.fullmatch(i["chat"])
                or i["chat"] in seen):
            continue
        mark = marks.get(i["chat"])
        title = i.get("title")
        engine = i.get("engine", "claude")
        if engine not in ACCESS or (mark is not None and mark["engine"] == "studio" and not include_studio):
            continue
        seen.add(i["chat"])
        if mark is not None and mark["new_draft"]:
            drafts.append(i["chat"])
        items.append({"chat": i["chat"], "engine": mark["engine"] if mark is not None else engine,
                      "title": title if isinstance(title, str) else None,
                      "created": _time(i.get("created")), "modified": _time(i.get("modified")),
                      "origin": "studio" if i.get("tag") == "studio" or (mark is not None and mark["origin"] == "studio") else "other",
                      "state": mark["state"] if mark is not None else "open", "running": bool(i.get("running")),
                      "asking": bool(i.get("asking")),
                      **({"queue_paused": True} if i.get("running") and i.get("queue_paused") is True else {})})
    if drafts:
        state.DB.execute("UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ?"
                         " AND session_id IN (SELECT value FROM json_each(?))", (aid, pid, json.dumps(drafts)))
    for chat, mark in marks.items():
        if mark["engine"] == "studio" and not include_studio:
            continue
        if chat not in seen and mark["project"] == pid and mark["state"] == "open":
            empty = mark["new_draft"] and complete
            items.append({"chat": chat, "engine": mark["engine"], "title": None, "created": mark["created"], "modified": mark["updated"],
                          "origin": mark["origin"], "state": mark["state"], "running": False, "asking": False,
                          **({"empty": True} if empty else {"unknown": True})})
    items.sort(key=lambda i: (i["state"] == "closed", -(i["modified"] or 0)))
    return {"items": items, **({"complete": False} if not complete else {})}


@router.post("/agents/{aid}/projects/{pid}/chats")
async def new_chat(aid: int, pid: str, request: Request):
    """Номер сессии заводит студия (SDK примет заданный `session_id`); мост не зовётся — строка без хода
    безвредна, даже если компьютер уже закрыт. Поэтому открытость их и не сдерживает: строк и событий
    `session_start` (история подключений неудаляема) — не больше NEW_CHATS_PER_MIN на компьютер в минуту."""
    operations.check(request.state.user.id)
    agent = own_agent(request, aid)
    operations.check(agent["user_id"])
    check_pid(pid)
    project_access.editable(request, aid, pid)
    engine = chat_engine(request, aid)
    if engine != "claude":
        require_engine(aid, engine)
    elif (link := bridge.LINKS.get(aid)) is not None and link.hello.get("claude_installed") is False:
        raise _refuse(409, "unsupported", "Установите Claude Code на компьютере")
    chat, now = str(uuid.uuid4()), clock.NOW()
    recent = NEW_CHATS.setdefault(aid, deque())
    while recent and now - recent[0] >= 60:
        recent.popleft()
    if len(recent) >= NEW_CHATS_PER_MIN:
        raise _refuse(429, "too_many", TOO_MANY)
    state.DB.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine,"
                     " origin, new_draft) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, 'studio', 1)",
                     (agent["user_id"], aid, pid, chat, now, now, engine))
    recent.append(now)  # Между проверкой лимита и INSERT нет await; отказ БД не расходует лимит.
    _event(request, agent, "session_start")
    return JSONResponse({"chat": chat, "engine": engine}, status_code=201)


@router.patch("/agents/{aid}/projects/{pid}/chats/{chat}")
async def set_chat_state(aid: int, pid: str, chat: str, body: ChatState, request: Request):
    """Своя строка есть — только она, без моста. Нет — строка заводится, лишь если сессия есть на машине
    (`history` с `limit` 1: нет — 404 `not_found`, закрыт компьютер — `closed`): иначе любая сессия без PIN
    писала бы отметки без предела, а закрытая чужая сессия, вычищенная на машине, стала бы «призраком»."""
    agent = own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    uid = agent["user_id"]
    operations.check(request.state.user.id)
    operations.check(uid)
    engine = chat_engine(request, aid, chat)
    if state.DB.execute("UPDATE code_chats SET state = ?, updated = ? WHERE user_id = ? AND agent_id = ?"
                        " AND session_id = ? AND project = ?", (body.state, clock.NOW(), uid, aid, chat, pid)).rowcount == 0:
        await code_transport.ask(request, aid, "history", project=pid, chat=chat, before=None, limit=1)
        operations.check(uid)
        now = clock.NOW()
        if not state.DB.execute("INSERT INTO code_chats(user_id, agent_id, project, session_id, state, created, updated, engine)"
                                " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(agent_id, session_id)"
                                " DO UPDATE SET state=excluded.state, updated=excluded.updated WHERE project=excluded.project",
                                (uid, aid, pid, chat, body.state, now, now, engine)).rowcount:
            raise _refuse(404, "not_found", "чат не найден")
    return {"state": body.state}


@router.put("/agents/{aid}/projects/{pid}/chats/{chat}/title")
async def rename_chat(aid: int, pid: str, chat: str, body: ChatTitle, request: Request):
    """Своё название сессии — просьба `chat_rename` мосту с `hello.chat_manage`: название хранит помощник
    (`custom-title` Claude Code, имя thread Codex), студия его не помнит. Только владельцу компьютера."""
    project_access.owner(request, aid)
    check_pid(pid)
    check_chat(chat)
    title = body.title.strip()
    if not title:
        raise _refuse(422, "title", "нужно название")
    require_capability(aid, "chat_manage")
    await code_transport.ask(request, aid, "chat_rename", project=pid, chat=chat, title=title)
    return {"title": title}


@router.delete("/agents/{aid}/projects/{pid}/chats/{chat}", status_code=204)
async def delete_chat(aid: int, pid: str, chat: str, request: Request):
    """«Удалить сессию» — только начатую студией (строка `code_chats` с `origin` `studio` или метка моста `studio`,
    как «студия» в списке) и только владельцу
    компьютера: мост удаляет её штатным способом помощника (`chat_delete`); сессии на машине нет («Новый чат» без
    хода) — тоже удаление. Затем — строка `code_chats`, ссылки «Поделиться» на сессию (и прежние ссылки участников:
    снимок живёт до удаления исходного чата), вкладки владельца и участников, отметка «непрочитано»."""
    project_access.owner(request, aid)
    check_pid(pid)
    check_chat(chat)
    uid = request.state.user.id
    row = state.DB.execute("SELECT origin FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ?"
                           " AND session_id = ?", (uid, aid, pid, chat)).fetchone()
    require_capability(aid, "chat_manage")
    if row is None or row["origin"] != "studio":
        # Как «студия» в списке: и метка моста (сессии, начатые до `code_chats.origin` или другой Студией).
        listed = (await code_transport.ask(request, aid, "chats", project=pid)).get("items")
        if not any(isinstance(i, dict) and i.get("chat") == chat and i.get("tag") == "studio"
                   for i in (listed if isinstance(listed, list) else [])):
            raise _refuse(409, "not_studio", "удалить можно только сессию, начатую в Студии")
    try:
        await code_transport.ask(request, aid, "chat_delete", quiet=True, project=pid, chat=chat)
    except HTTPException as e:
        if e.detail["code"] != "not_found":
            _warn(request, aid, "chat_delete", e)
            raise
    import workspace                     # он импортирует этот модуль: на загрузке — кольцо
    state.DB.execute("DELETE FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ? AND session_id = ?",
                     (uid, aid, pid, chat))
    state.DB.execute("DELETE FROM chat_shares WHERE agent_id = ? AND project = ? AND session_id = ?", (aid, pid, chat))
    workspace.drop_chat(aid, pid, chat)
    code_attention.forget(aid, chat)
    return Response(status_code=204)


def _new_chat(request: Request, aid: int, pid: str, chat: str, e: HTTPException) -> bool:
    """Мост не знает чата, а студия его завела («Новый чат», хода ещё не было — сессии на машине нет)."""
    return e.detail["code"] == "not_found" and state.DB.execute(
        "SELECT 1 FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ? AND session_id = ?",
        (own_agent(request, aid)["user_id"], aid, pid, chat)).fetchone() is not None


@router.get("/agents/{aid}/projects/{pid}/chats/{chat}")
async def history(aid: int, pid: str, chat: str, request: Request, before: int | None = None):
    """Страница истории от моста; новый чат студии без хода — пустая страница, а не 404."""
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    attention = code_attention.revision(aid, pid, chat) if before is None else None
    try:
        data = await code_transport.ask(request, aid, "history", quiet=True, project=pid, chat=chat, before=before,
                         limit=HISTORY_TAIL if before is None else HISTORY_PAGE)
        return _relay({**data, **({"attention": attention} if attention else {})})
    except HTTPException as e:
        if _new_chat(request, aid, pid, chat, e):
            return {"items": [], "start": 0, "total": 0}
        _warn(request, aid, "history", e)
        raise


def _editable_prompt(request, aid, pid, chat):
    project_access.owner(request, aid)
    if state.DB.execute("SELECT 1 FROM project_members m WHERE agent_id = ? AND project = ? AND "
                        + project_access.LIVE + " LIMIT 1", (aid, pid, clock.NOW())).fetchone():
        raise _refuse(409, "unsupported", "Изменение истории доступно в личных проектах")
    if chat_engine(request, aid, chat) != "codex":
        raise _refuse(409, "unsupported", "Этот помощник не поддерживает замену отправленного сообщения")
    require_capability(aid, "codex_prompt_revert")


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/message/delete", status_code=204)
async def delete_message(aid: int, pid: str, chat: str, body: MessagePoint, request: Request):
    check_pid(pid)
    check_chat(chat)
    _editable_prompt(request, aid, pid, chat)
    await code_transport.ask(request, aid, "message_delete", project=pid, chat=chat, message_id=body.message_id)
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/seen", status_code=204)
async def chat_seen(aid: int, pid: str, chat: str, body: ChatSeen, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    await agent_access(aid, request)
    code_attention.seen(aid, pid, chat, body.attention, request.state.user.id)
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/seen", status_code=204)
async def project_seen(aid: int, pid: str, body: ProjectSeen, request: Request):
    """Как `chat_seen`, пачкой для одного проекта: свой компьютер или выданный проект, открытый PIN, CSRF (guard)."""
    own_agent(request, aid)
    check_pid(pid)
    await agent_access(aid, request)
    for item in body.items:
        code_attention.seen(aid, pid, item.chat, item.attention, request.state.user.id)
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/state")
async def chat_state(aid: int, pid: str, chat: str, body: ChatSettings, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    if body.additional_directories:                 # в `ask` наблюдателю — 403; раньше возможностей моста
        project_access.editable(request, aid, pid)
    if body.access == "danger-full-access":
        project_access.owner(request, aid)
    engine = chat_engine(request, aid, chat)
    if body.access is not None and body.access not in ACCESS[engine]:
        raise _refuse(422, "access", "такого режима доступа нет у помощника")
    if engine in bridge.ENGINE_FEATURES and body.access not in (None, "default"):
        require_engine_feature(aid, engine, "rights")
    link = bridge.LINKS.get(aid)
    if link is not None and not link.hello.get("chat_state"):
        raise _refuse(409, "unsupported", "обновите мост для чтения настроек и контекста")
    # Мост проверяет помощника, открытость компьютера и значения по собственному каталогу.
    return _relay(await code_transport.ask(request, aid, "state", project=pid, chat=chat, model=body.model,
                            effort=body.effort, access=body.access, **_agent_settings(aid, engine, body)))


def _agent_settings(aid, engine, body):
    link = bridge.LINKS.get(aid)
    if link and link.hello.get("android_v1"):
        if (engine != "studio" or body.access not in (None, "default") or body.agent_mode or body.additional_directories
                or body.android_mode == "system"):
            raise _refuse(422, "invalid", "Выберите режим управления телефоном")
        return {"android_mode": body.android_mode} if body.android_mode else {}
    if body.android_mode:
        raise _refuse(422, "invalid", "Режим телефона доступен только на Android")
    extra = body.model_dump(include={'agent_mode', 'additional_directories'}, exclude_none=True)
    if extra:
        if engine == "antigravity":
            for field, feature in (("agent_mode", "modes"), ("additional_directories", "directories")):
                if field in extra:
                    require_engine_feature(aid, engine, feature)
        elif engine == "opencode":
            require_capability(aid, 'opencode_features')
        else:
            raise _refuse(422, 'invalid', 'Эти настройки недоступны у выбранного помощника')
        directories = extra.get('additional_directories', [])
        if any(not 1 <= len(path) <= 1024 or any(ord(c) < 32 or c in '*?' for c in path) for path in directories):
            raise _refuse(422, 'invalid', 'Нужны полные пути каталогов без шаблонов')
    return extra


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/turn")
async def turn(aid: int, pid: str, chat: str, request: Request):
    return await _turn_input(aid, pid, chat, request, "turn")


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/steer")
async def steer(aid: int, pid: str, chat: str, request: Request):
    return await _turn_input(aid, pid, chat, request, "steer")


async def _turn_input(aid: int, pid: str, chat: str, request: Request, op: str):
    """Ход: просьба `turn` мосту, затем его события потоком SSE до `done` или `offline`. Модель и усилие
    сверяются со знакомством моста; канала нет — их не сверить, и `ask` скажет `offline`.
    С `request_id` (страница повторяет отправку после обрыва связи) ход и уточнение принимаются один раз:
    повтор ждёт исхода первой просьбы и, если её приняли, отвечает JSON `{"repeat": "turn"|"steer", …}`
    вместо второй просьбы мосту (`RECEIPTS`); отказ первой повтор не держит."""
    agent = own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    raw = await auth.small_body(request, TURN_BODY_MAX)
    if raw is None:
        raise _refuse(413, "too_large", "задание больше предела")
    try:
        body = Turn.model_validate(json.loads(raw))
    except (ValueError, RecursionError):
        # слова — с действующим числом моста (у 0.47 — 8); канал после разбора берётся заново ниже
        link = bridge.LINKS.get(aid)
        counts = bridge.turn_limits(link.hello) if link is not None else bridge.LIMITS_MAX
        raise _refuse(422, "invalid", f"нужны текст и до {counts['attachments']} вложений") from None
    if (not body.text.strip() and not body.images and not body.attachments) or len(body.text) > TEXT_MAX:
        raise _refuse(422, "text", NO_TEXT)
    before_decode = bridge.LINKS.get(aid)
    _turn_counts(before_decode, len(body.images), len(body.attachments))
    images = await asyncio.to_thread(_turn_images, body.images)
    attachments = await asyncio.to_thread(_turn_attachments, body.attachments, images)
    link = bridge.LINKS.get(aid)
    if link is not before_decode:
        _turn_counts(link, len(images), len(attachments))
    if op == "steer" and link is not None and not link.hello.get("chat_control"):
        raise _refuse(409, "unsupported", "Обновите мост для отправки уточнений во время работы")
    if op == "steer" and body.mode == "queue":
        require_capability(aid, "queue_edit")
    engine = chat_engine(request, aid, chat)
    if body.replace_message_id is not None:
        if op != "turn":
            raise _refuse(422, "invalid", "Во время хода заменять сообщения нельзя")
        _editable_prompt(request, aid, pid, chat)
    if engine != "claude":
        require_engine(aid, engine)
    opencode_settings = _agent_settings(aid, engine, body)
    if body.access is not None and body.access not in ACCESS[engine]:
        raise _refuse(422, "access", "такого режима доступа нет у помощника")
    if body.access == "danger-full-access":
        project_access.owner(request, aid)
    if engine in bridge.ENGINE_FEATURES and body.access not in (None, "default"):
        require_engine_feature(aid, engine, "rights")
    if link is not None:
        if body.access is not None and not link.hello.get("chat_state"):
            raise _refuse(409, "unsupported", "обновите мост для выбора прав доступа")
        if images and link.hello.get("images") is not True:
            raise _refuse(409, "unsupported", "обновите мост на компьютере для отправки изображений")
        if attachments and link.hello.get("attachments") is not True:
            raise _refuse(409, "unsupported", "обновите мост на компьютере для отправки вложений")
        if not link.hello.get("large_attachments"):
            sizes = [len(item["data"]) // 4 * 3 - item["data"][-2:].count("=") for item in [*images, *attachments]]
            if any(size > 5 * 1024 * 1024 for size in sizes) or sum(sizes) > 8 * 1024 * 1024:
                raise _refuse(409, "unsupported", "Обновите мост на компьютере для вложений до 10 МиБ и 30 МиБ на сообщение")
        catalog = (studio_cli.catalog() if engine == "studio" else
                   link.hello if engine == "claude" else link.hello.get(engine, {}))
        efforts = catalog.get("efforts", ())
        if body.model is not None:
            model = next((m for m in catalog.get("models", ()) if m["id"] == body.model), None)
            if model is None:
                raise _refuse(422, "model", NO_MODEL)
            efforts = model.get("efforts", efforts)
        if body.effort is not None and body.effort not in efforts:
            raise _refuse(422, "effort", NO_EFFORT)
    key = (request.state.user.id, aid, pid, chat, engine, body.request_id) if body.request_id is not None else None
    if link and link.hello.get("android_v1"):
        if not key:
            raise _refuse(422, "invalid", "Для телефона нужен идентификатор отправки")
        opencode_settings["turn_receipt"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()
    if (prior := await _prior(key)) is not None:
        return _repeated(request, aid, *prior)
    if op == "steer":
        receipt = hashlib.sha256(json.dumps(key).encode()).hexdigest() if key and link and link.hello.get("steer_receipts") else None
        return _relay(await _first(key, op, code_transport.ask(request, aid, "steer", project=pid, chat=chat, text=body.text,
                                                **({"receipt": receipt} if receipt else {}),
                                                **({"mode": "queue"} if body.mode == "queue" else {}),
                                                **({"attachments": attachments} if attachments else {}),
                                                **({"images": images} if images else {}))))
    state.DB.execute("UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ? AND session_id = ?",
                     (aid, pid, chat))
    # Push хода — начавшему его участнику; не принят — прежний адресат идущего хода.
    member = request.state.user.id if agent["user_id"] != request.state.user.id else None
    initiator_back = bridge.initiated(aid, chat, member, pid)
    # до просьбы, как `initiated`: зеркало после хода — той же сессией; ход участника зеркала не трогает;
    # не принят — запись идущего хода остаётся какой была
    owner_back, owner_accepted = bridge.owner_turn(aid, chat, pid, request if member is None else None)
    # до просьбы, как `_watched`; окно, начавшее ход, читает этот поток — оно смотрит чат (`bridge.windows`)
    q = bridge.watch(aid, chat, bridge.tag(request.state.digest), request.state.user.id, _window(request), pid)
    try:
        data = await _first(key, op, code_transport.ask(request, aid, "turn", chat=chat, project=pid, text=body.text,
                                         model=body.model, effort=body.effort,
                                         **opencode_settings,
                                         **({"replace_message_id": body.replace_message_id} if body.replace_message_id else {}),
                                         **({"access": body.access} if body.access is not None else {}),
                                         **({"attachments": attachments} if attachments else {}),
                                         **({"images": images} if images else {})))
    except BaseException as error:
        bridge.unwatch(aid, chat, q)

        def undo() -> None:
            initiator_back()
            owner_back()
        _turn_back(key, undo, error)
        raise
    log.info("пользователь %d: компьютер %d — ход", request.state.user.id, aid)
    turn_id = data.get("turn")
    owner_accepted(turn_id)
    if engine == "studio":
        now = clock.NOW()
        state.DB.execute("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,engine)"
                         " VALUES(?,?,?,?,'open',?,?,'studio') ON CONFLICT(agent_id,session_id) DO NOTHING",
                         (agent["user_id"], aid, pid, chat, now, now))
    return _Watch(aid, chat, q, request.state.digest,
                  first=("turn", {"turn": turn_id if isinstance(turn_id, str) else None}), pid=pid, studio=engine == "studio")


class Claim(BaseModel):
    fork: bool = False


class QueueEdit(BaseModel):
    request_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    version: int = Field(ge=1, strict=True)
    text: str | None = Field(max_length=TEXT_MAX)


class QueuePause(BaseModel):
    paused: bool = Field(strict=True)


class UnsentAck(BaseModel):
    items: list[str] = Field(min_length=1, max_length=200)
    versions: dict[str, int] = Field(default_factory=dict, max_length=200)


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/queue/recovered", status_code=204)
async def unsent_ack(aid: int, pid: str, chat: str, body: UnsentAck, request: Request):
    # Мост подтверждает только возврат собственного текста отправителю, очередь проекта не меняется.
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    if any(not re.fullmatch(r"[0-9a-f]{16}", item) for item in body.items):
        raise _refuse(422, "invalid", BAD_BODY)
    link = bridge.LINKS.get(aid)
    if link and link.hello.get("unsent_recovery"):
        await code_transport.ask(request, aid, "unsent_ack", project=pid, chat=chat, items=body.items, passive=True,
                  **({"versions": body.versions} if body.versions else {}))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/queue/pause")
async def queue_pause(aid: int, pid: str, chat: str, body: QueuePause, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    require_capability(aid, "queue_edit")
    return _relay(await code_transport.ask(request, aid, "queue_pause", project=pid, chat=chat, paused=body.paused))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/queue")
async def queue_edit(aid: int, pid: str, chat: str, body: QueueEdit, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    require_capability(aid, "queue_edit")
    return _relay(await code_transport.ask(request, aid, "queue_edit", project=pid, chat=chat, **body.model_dump()))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/claim")
async def claim(aid: int, pid: str, chat: str, body: Claim, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    link = bridge.LINKS.get(aid)
    if link is not None and not link.hello.get("chat_control"):
        raise _refuse(409, "unsupported", "Обновите мост для переноса управления сессией")
    return _relay(await code_transport.ask(request, aid, "claim", project=pid, chat=chat, fork=body.fork))


@router.get("/agents/{aid}/projects/{pid}/chats/{chat}/live")
async def live(aid: int, pid: str, chat: str, request: Request):
    """Вернуться к чату: хода нет — одно `idle`; идёт — снимок (мост шлёт его за ответом на `watch`), дальше
    события. Студия хода не помнит: всё состояние — у моста. Новый чат студии без хода — тоже `idle`.
    Компьютер не на связи — поток ожидания: `offline {wait: true}`, пинги, затем `online`, как только мост
    вернулся (`bridge.attach`), — страница сразу открывает `live` снова, без опроса. Прежняя страница видит в
    `offline` обычный конец потока и опрашивает, как раньше."""
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    try:
        studio = chat_engine(request, aid, chat) == "studio"
        q, data = await _watched(request, aid, chat, "watch", quiet=True, project=pid)
    except HTTPException as e:
        if e.detail["code"] == "offline":
            q = bridge.watch(aid, chat, bridge.tag(request.state.digest), request.state.user.id, _window(request), pid)
            if aid in bridge.LINKS:                  # вернулся, пока шёл отказ: ждать нечего
                q.put_nowait(("online", None))
            return _Watch(aid, chat, q, request.state.digest, first=("offline", {"wait": True}), live=True, pid=pid, studio=studio)
        if not _new_chat(request, aid, pid, chat, e):
            _warn(request, aid, "watch", e)
            raise
        q, data = None, {}
    unsent = _unsent(data.get("unsent"), request.state.user.id)
    if data.get("running") is not True:
        if q is not None:
            bridge.unwatch(aid, chat, q)
        return StreamingResponse(_idle(unsent, request.state.digest, (aid, pid), studio=studio), media_type="text/event-stream",
                                 headers=SSE_HEADERS)
    first = ("unsent", {"unsent": unsent}) if unsent else None
    return _Watch(aid, chat, q, request.state.digest, first=first, live=True, pid=pid, studio=studio)


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/answer", status_code=204)
async def answer(aid: int, pid: str, chat: str, body: Answer, request: Request):
    """Ответ на карточку — мосту как есть: о самой карточке студия ничего не помнит (перезапуск, другая
    вкладка), её нет у моста — 410 `gone`. Закрытие карточки (`asked`) мост шлёт всем наблюдателям. Мосту с
    `hello.answer_takeover` — и окна, что смотрят чат (`bridge.windows`): окно-владельца хода никто не смотрит —
    ответ из другого окна мост примет и передаст ему управление, без «Продолжить здесь»."""
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    link = bridge.LINKS.get(aid)
    watched = {"watched": bridge.windows(aid, chat, pid)} if link is not None and link.hello.get("answer_takeover") else {}
    await code_transport.ask(request, aid, "answer", project=pid, chat=chat, request_id=body.request_id, decision=body.decision,
              message=body.message, answers=body.answers, **watched)
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/stop", status_code=204)
async def stop(aid: int, pid: str, chat: str, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    await code_transport.ask(request, aid, "stop", project=pid, chat=chat)
    return Response(status_code=204)
