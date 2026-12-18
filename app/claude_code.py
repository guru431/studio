"""Раздел «Claude Code»: `/api/code/*` поверх канала моста (спека 2026-10-28-studio-claude-code-design, 6.3,
6.5–6.7; просьбы и отказы — протокол docs/superpowers/specs/2026-10-28-studio-code-bridge-protocol.md, §2.2, §3–§5).

- Студия ретранслирует: каждый запрос владельца — просьба мосту (`bridge.call`) с признаком сессии
  `bridge.tag` (не дайджест и не токен); ответ моста — браузеру как есть (`data`), отказ — его кодом и словами
  со статусом по `STATUS`. Проекты, чаты, история, файлы на сервере не оседают: источник правды — машина.
- Открыть компьютер — `open` с PIN-ом: PIN проверяет мост, сервер его не хранит и в журнал не пишет; итог —
  в историю подключений (`open`, `pin_ok`, `pin_fail`). Мост исполняет просьбы только открытых сессий, иначе —
  отказ `closed`, у нас 409: 423 раздел не отдаёт никогда — его ловит экран блокировки страницы.
- Своё студия держит только в `code_chats`: какие чаты она завела и открыт ли чат (понятие студии, в Claude
  Code его нет). Список чатов — слияние сессий машины с этими отметками; записи на GET нет.
- Чужой компьютер, `pid` и `chat` не того вида — 404 и 422 до моста: ему не уходит ни одной просьбы.
- В строке запроса — только id (`agent_id`, `pid` — 16 hex, `chat` — UUID): её пишет журнал Apache. Имена
  проектов, PIN, тексты — только в теле. Журнал службы — «пользователь N: компьютер M — <op>: <код>» на
  отказ, без имён и текстов.
- Открытость кончается и для потоков: поток хода и `live` помнит свою сессию — `bridge.forget` (заперлась,
  отперлась) кладёт в его очередь `closed`, а сам поток на тике пинга и на событиях (не чаще `CHECK_SEC`)
  сверяет строку сессии: вышли, погасили, истекла или заперта по сроку отметки — `event: closed` и конец.
- Данные моста браузеру — только ASCII-JSON без NaN (`_BridgeJSON`): одинокий суррогат или `NaN` из JSON
  моста дали бы 500; не закодировать — 502 `bridge`. Ответ моста как есть (`history`, `files`, `git`) —
  готовым `Response` (`_relay`): `jsonable_encoder` FastAPI падал бы 500 на глубокой вложенности. Отказы идут
  обычным ответом FastAPI: суррогаты из их слов убирает `bridge._refusal`.
- Имя модуля — не `code.py`: каталог службы стоит в `sys.path` первым, и такой файл заслонил бы стандартный
  `code`, а его берёт `pdb` (pytest импортирует `pdb` при старте и падал бы).
"""
import asyncio
import base64
import codecs
import io
import zipfile
import hashlib
import json
import logging
import math
import re
import sqlite3
import unicodedata
import uuid
from collections import deque
from typing import Any, Literal
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, StrictInt, field_validator, model_validator
from PIL import Image, UnidentifiedImageError

import auth
import bridge
import clock
import code_attention
import code_visualizations
import lock_policy
import media
import mirror_groups
import ocr_render
import operations
import project_access
import state
import studio_cli

log = logging.getLogger("studio")
ODD = "мост ответил непонятно"


def _encode(content: Any) -> bytes:
    """JSON только ASCII и без NaN/Infinity (Python их читает, в JSON их нет); не закодировать — 502 `bridge`."""
    try:
        return json.dumps(content, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()
    except (ValueError, RecursionError):
        raise _refuse(502, "bridge", ODD) from None


class _BridgeJSON(JSONResponse):
    """Ответ раздела — `_encode`."""

    def render(self, content: Any) -> bytes:
        return _encode(content)


def _relay(data: dict) -> Response:
    """Ответ моста браузеру как есть — готовым `Response`, мимо `jsonable_encoder` FastAPI: его рекурсия (предел
    ~1000) падала 500 на вложенности, которую пропускает разбор кадра моста."""
    return Response(_encode(data), media_type="application/json")


router = APIRouter(prefix="/api/code", default_response_class=_BridgeJSON)

PID_RE = re.compile(r"[0-9a-f]{16}")
STATUS = {"closed": 409, "pin": 403, "pin_locked": 403, "pin_needed": 409, "not_found": 404, "outside": 403,
          "too_large": 413, "binary": 415, "conflict": 409, "busy": 409, "running": 409, "idle": 409, "gone": 410,
          "not_git": 409, "git_unavailable": 409, "invalid": 422, "read_only": 409, "unsupported": 409, "owned": 409, "exists": 409,
          "desktop_disabled": 409, "desktop_unavailable": 409, "writer_active": 409}
PIN_MAX = 64
TEXT_MAX = 100_000
IMAGE_MAX = 10 * 1024 * 1024
IMAGES_MAX = 30 * 1024 * 1024
TURN_BODY_MAX = 44 * 1024 * 1024  # base64 30 МиБ + текст и JSON, в пределах кадра 48 МиБ
FILE_MAX = 2 * 1024 * 1024
FILE_BODY_MAX = 3 * 1024 * 1024
FILE_PREVIEW_MAX = 50 * 1024 * 1024
FILE_PREVIEW_CHUNK = 4 * 1024 * 1024
PREVIEW_SLOTS = asyncio.Semaphore(2)
RAW_MAX = 10 * 1024 * 1024
PATH_MAX = 1024
HISTORY_PAGE = 30
HISTORY_TAIL = 12
PING_SEC = 15
CHECK_SEC = 1                    # поток сверяет свою сессию на событиях не чаще
PDF_TTL_SEC = 300
TITLE_MAX = 200                  # знаков своего названия сессии (`sessions.TITLE_MAX` моста)
PDF_RENDERS = 2                  # страниц PDF раздела в потоках сразу: остальные ждут на цикле, а не в пуле
NEW_CHATS_PER_MIN = 10           # «Новых чатов» на компьютер за минуту (строки code_chats и события session_start)
MEMBER = "участник"              # устройство строки истории владельца о новом чате участника
ANSWER_MAX = 2000                # знаков в словах отказа и в каждом вопросе и ответе
SEARCH_WAIT = 20                 # с ожидания ответа `chat_search_all`: мост ищет до 16 с (`discovery.SEARCH_SECONDS` + 1)
ANSWERS_MAX = 20                 # пар «вопрос → ответ»
NO_TEXT = "задание пустое или длиннее 100 000 знаков"
TOO_MANY = "слишком много новых чатов — подождите минуту"
#: компьютер → отметки времени его «Новых чатов» за последнюю минуту (память процесса)
NEW_CHATS: dict[int, deque] = {}
NO_MODEL = "такой модели нет на компьютере"
NO_EFFORT = "такого усилия нет на компьютере"
ACCESS = {"codex": ("read-only", "workspace-write", "danger-full-access"),
          "claude": ("default", "auto", "acceptEdits", "plan", "bypassPermissions", "dontAsk"),
          "opencode": ("default", "auto"),
          "deepseek": ("default", "read-only", "workspace-write", "danger-full-access"),
          "antigravity": ("default", "danger-full-access"),
          "pi": ("default", "read-only", "danger-full-access")}
ACCESS["studio"] = ACCESS["claude"]


def require_engine_feature(aid, engine, feature):
    link = bridge.LINKS.get(aid)
    if link is not None and feature not in link.hello.get(engine, {}).get("features", ()):
        raise _refuse(409, "unsupported", "Этот режим или действие недоступны у выбранного помощника")


class Open(BaseModel):
    pin: str | None = Field(None, max_length=PIN_MAX)


class NewProject(BaseModel):
    root: str = Field(pattern=r"^[0-9a-f]{16}$")
    name: str = Field(min_length=1, max_length=120)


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


class DiscoveryQuery(BaseModel):
    query: str = Field(max_length=200, pattern=r"^[^\x00-\x1f]*$")


class WorktreeName(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,30}$")


class ForkPoint(BaseModel):
    message_id: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")


class SubagentId(BaseModel):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class HistoryImage(BaseModel):
    message_id: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
    index: StrictInt = Field(ge=0, lt=32)


class TurnImage(BaseModel):
    mime: Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
    data: str = Field(max_length=(IMAGE_MAX + 2) // 3 * 4)


class TurnAttachment(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    mime: str = Field(default="application/octet-stream", max_length=200,
                      pattern=r"^[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+$")
    data: str = Field(max_length=(IMAGE_MAX + 2) // 3 * 4)


class ChatSettings(BaseModel):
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


class _Receipt:
    """Просьба `turn`/`steer` с `request_id`: задача `ask` (её не обрывает обрыв запроса) и время."""

    def __init__(self, op: str, task: asyncio.Future):
        self.op, self.task, self.at = op, task, clock.NOW()


#: (учётка, компьютер, чат, request_id) → _Receipt — память процесса: повтор отправки после обрыва связи
#: не просит мост второй раз. Принятая живёт RECEIPT_SEC; отказ квитанцию снимает — повтор разрешён.
RECEIPTS: dict[tuple[int, int, str, str], _Receipt] = {}
RECEIPT_SEC = 600
RECEIPTS_MAX = 1000


def _expire_receipts() -> None:
    now = clock.NOW()
    for key in [key for key, held in RECEIPTS.items() if held.task.done() and now - held.at > RECEIPT_SEC]:
        del RECEIPTS[key]
    extra = len(RECEIPTS) - RECEIPTS_MAX       # сверх предела — старейшие завершённые (идущие ждут их повторы)
    if extra > 0:
        for key in [key for key, held in RECEIPTS.items() if held.task.done()][:extra]:
            del RECEIPTS[key]


def _accepted(error: BaseException | None) -> dict | None:
    """Ответ моста, если отказ `ask` пришёл, когда мост просьбу уже принял (сеанс Студии заперт или закрыт, выдачу
    сняли): ход идёт — квитанцию, адресата push и запись синхронизации не откатывают; иначе None."""
    return getattr(error, "accepted", None)


def _refused(t: asyncio.Future) -> bool:
    """Просьба под квитанцией кончилась отказом моста (или отменой), а не принятым ходом."""
    return t.cancelled() or t.exception() is not None and _accepted(t.exception()) is None


async def _prior(key: tuple | None) -> tuple[str, dict] | None:
    """Принятая раньше просьба с той же квитанцией — (op, ответ моста), и когда ответ запросу закрыл отказ сеанса
    (`_accepted`); идёт — ждёт её исхода; не было или отказ моста — None."""
    while key is not None:
        _expire_receipts()
        held = RECEIPTS.get(key)
        if held is None:
            return None
        try:
            return held.op, await asyncio.shield(held.task)
        except Exception as error:                  # отказ первой: квитанция снята, повтор просит мост сам
            if (data := _accepted(error)) is not None:
                return held.op, data
            if RECEIPTS.get(key) is held:
                del RECEIPTS[key]
    return None


def _first(key: tuple | None, op: str, call):
    """Просьба мосту под квитанцией: отдельной задачей — обрыв первого запроса её не отменяет, повтор ждёт её же."""
    if key is None:
        return call
    task = asyncio.ensure_future(call)
    held = RECEIPTS[key] = _Receipt(op, task)

    def failed(t: asyncio.Future) -> None:
        if _refused(t) and RECEIPTS.get(key) is held:
            del RECEIPTS[key]

    task.add_done_callback(failed)
    return asyncio.shield(task)


def _turn_back(key: tuple | None, undo, error: BaseException | None = None) -> None:
    """Ход не получил ответа (`error` — что прервало запрос): `undo()` возвращает поставленное до просьбы — прежнего
    адресата push (`bridge.initiated`) и запись синхронизации после хода (`bridge.owner_turn`). Возвращает лишь
    отказ моста: просьба под квитанцией, оборванная только обрывом запроса, идёт дальше, а ход, принятый мостом до
    отказа сеанса (`_accepted`), идёт — иначе push хода участника ушёл бы владельцу, а принятый ход владельца
    остался бы без синхронизации."""
    held = RECEIPTS.get(key) if key is not None else None
    if held is None:                               # без квитанции или отказ уже снял её
        if _accepted(error) is None:
            undo()
        return

    def back(t: asyncio.Future) -> None:
        if _refused(t):
            undo()

    if held.task.done():
        back(held.task)
    else:
        held.task.add_done_callback(back)


def _repeated(request: Request, aid: int, op: str, data: dict) -> Response:
    """Ответ повтору: ход или уточнение уже у моста — второй раз не просим (`repeat` — что принято первым)."""
    log.info("пользователь %d: компьютер %d — %s повтором", request.state.user.id, aid, op)
    if op == "turn":
        turn_id = data.get("turn")
        return _relay({"repeat": "turn", "turn": turn_id if isinstance(turn_id, str) else None})
    return _relay({**data, "repeat": "steer"})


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
        if len(raw) > IMAGE_MAX or total > IMAGES_MAX:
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
        if len(raw) > IMAGE_MAX or total > IMAGES_MAX:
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


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def own_agent(request: Request, aid: int, *, shared: bool = False, pid: str | None = None) -> sqlite3.Row:
    """Компьютер учётки запроса, иначе 404 с `computer: true` — страница отличает его от `not_found` моста (нет
    файла, сессии). Его зовёт каждый маршрут раздела — заодно уходит память PDF по сроку."""
    _expire_pdfs()
    code_visualizations.expire()
    return project_access.agent(request.state.user.id, aid, pid or request.path_params.get("pid"), shared=shared)


def check_pid(pid: str) -> str:
    if PID_RE.fullmatch(pid) is None:
        raise _refuse(422, "project", "неверный проект")
    return pid


def check_chat(chat: str) -> str:
    try:
        ok = str(uuid.UUID(chat)) == chat
    except ValueError:
        ok = False
    if not ok:
        raise _refuse(422, "chat", "неверный чат")
    return chat


def _warn(request: Request, aid: int, op: str, error: HTTPException) -> None:
    log.warning("пользователь %d: компьютер %d — %s: %s", request.state.user.id, aid, op, error.detail["code"])


async def ask(request: Request, aid: int, op: str, *, quiet: bool = False, passive: bool = False,
              reply_timeout: float | None = None, while_locked: bool = False, **args) -> dict:
    """Просьба мосту от сессии запроса; отказы — HTTPException с кодом моста или своим, в журнал — `_warn`
    (`quiet` — отказ пишет сам зовущий: `not_found` нового чата — норма). Строка с одиноким суррогатом (из JSON
    запроса) в кадр UTF-8 не ляжет — 422 до моста, а не «не на связи».

    Фоновая просьба (`passive` или заголовок страницы `X-Studio-Passive: 1` у опросов по таймеру) мосту с
    `hello.passive_requests` идёт с `passive: true`: он проверяет срок PIN компьютера, не продлевая его.
    Заголовок может только ужесточить доступ, поэтому ему можно верить. `while_locked` — см. `_session_open`."""
    passive = passive or request.headers.get("x-studio-passive") == "1"
    pid = args.get("project") or request.path_params.get("pid")
    agent = project_access.agent(request.state.user.id, aid, pid, shared=op in ("projects", "activity"))
    scope = None
    if agent["user_id"] != request.state.user.id:
        scope = project_access.projects(request.state.user.id, aid)
        if op not in ("projects", "activity") and pid is None:
            raise _refuse(404, "not_found", "нет такого компьютера", computer=True)
        args["shared_projects"] = [pid] if pid is not None else scope
        if project_access.role(request.state.user.id, aid, pid) == "viewer":
            # Наблюдатель: только читающие просьбы; мост ≥ 0.47.0 сверяет признак сам (защита в глубину).
            if op not in project_access.READ_OPS or args.get("additional_directories"):
                raise _refuse(403, "readonly", project_access.READONLY)
            args["shared_readonly"] = True
    if "chat" in args:
        window = request.headers.get("x-studio-window")
        if window is not None:
            if not re.fullmatch(r"[0-9a-f]{32}", window):
                raise _refuse(422, "invalid", "неверный идентификатор окна")
            args["window"] = window
        selected = chat_engine(request, aid, args["chat"])
        if selected != "claude":
            require_engine(aid, selected)
            args["engine"] = selected
    try:
        json.dumps(args, ensure_ascii=False).encode()
    except UnicodeEncodeError:
        raise _refuse(422, "invalid", BAD_BODY) from None
    try:
        link = bridge.LINKS.get(aid)
        if link is None:
            raise bridge.Offline()  # без знакомства поддержку таймера не проверить: ждать возвращения моста
        if scope is not None and not link.hello.get("project_sharing"):
            raise _refuse(409, "unsupported", "владелец должен обновить мост на компьютере до 0.19.0 для совместной работы")
        timeout = state.DB.execute("SELECT computer_pin_timeout FROM users WHERE id = ?",
                                   (request.state.user.id,)).fetchone()[0]
        if link.hello.get("pin_timeout"):
            args["idle_sec"] = timeout
        elif timeout != lock_policy.COMPUTER_TIMEOUT:
            raise _refuse(409, "unsupported", "обновите мост на компьютере до 0.9.0 для настройки таймера PIN")
        if passive and link.hello.get("passive_requests"):
            args["passive"] = True
        if op in ("steer", "watch", "unsent_ack") and link.hello.get("unsent_recovery"):
            args["actor"] = request.state.user.id
        if args.get("engine") == "studio":
            studio_cli.require(request.state.user.id)
            studio_cli.require(agent["user_id"])
            if op in ("state", "turn"):
                studio_cli.configure(request.state.user.id, aid, op, args)
        catalog_read = op in ("chats", "activity", "chat_search", "chat_search_all")
        if catalog_read and link.hello.get("studio") and studio_cli.allowed(request.state.user.id):
            args["include_studio"] = True
        metadata_read = op in ("state", "subagents")
        if metadata_read and link.metadata_reads >= 4:
            raise _refuse(429, "busy", "Дождитесь завершения чтения настроек")
        if metadata_read:
            link.metadata_reads += 1
        try:
            data = await bridge.call(aid, op, bridge.tag(request.state.digest),
                                     **({"timeout": reply_timeout} if reply_timeout is not None else {}), **args)
        except BaseException:
            if "studio_turn" in args:
                studio_cli.finish(aid, args["studio_turn"])
            raise
        finally:
            if metadata_read:
                link.metadata_reads -= 1
        # The computer may finish its work after logout, expiry, disable or a screen lock.
        # Keeping that result on the computer does not authorize delivery to this request.
        try:
            if not _session_open(request.state.digest, while_locked):
                raise _refuse(409, "closed", "Сеанс Студии закрыт")
            if scope is not None:
                project_access.agent(request.state.user.id, aid, pid, shared=pid is None)
            if args.get("engine") == "studio":
                studio_cli.require(request.state.user.id)
        except HTTPException as error:
            error.accepted = data          # мост просьбу уже принял: отказ — только про ответ запросу (`_accepted`)
            raise
        if catalog_read and isinstance(data.get("items"), list) and not studio_cli.allowed(request.state.user.id):
            data = {**data, "items": [i for i in data["items"] if isinstance(i, dict) and i.get("engine") != "studio"]}
        if scope is not None:
            if op in ("projects", "activity"):
                allowed = project_access.projects(request.state.user.id, aid)
                key = "pid" if op == "projects" else "project"
                data = {**data, "items": [i for i in data.get("items", [])
                        if isinstance(i, dict) and i.get(key) in allowed]}
            elif op == "state":
                data = _without_overlay(data)
        return data
    except bridge.Offline:
        error = _refuse(409, "offline", "компьютер не на связи")
    except TimeoutError:
        error = _refuse(504, "timeout", "компьютер не ответил")
    except bridge.BridgeError as e:
        status = STATUS.get(e.code)
        error = (_refuse(502, "bridge", "мост ответил непонятно") if status is None
                 else _refuse(status, e.code, e.message, **e.extra))
        error.agent_id = aid               # чей отказ: `open_without_pin` открывает только этот компьютер
    if not _session_open(request.state.digest, while_locked):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    if scope is not None:
        project_access.agent(request.state.user.id, aid, pid, shared=pid is None)
    if not quiet:
        _warn(request, aid, op, error)
    raise error


def chat_engine(request: Request, aid: int, chat: str | None = None) -> str:
    selected = request.query_params.get("engine")
    if selected is not None and selected not in ACCESS:
        raise _refuse(422, "engine", "неверный помощник")
    agent = own_agent(request, aid)
    row = state.DB.execute("SELECT engine, project FROM code_chats WHERE user_id = ? AND agent_id = ? AND session_id = ?",
                           (agent["user_id"], aid, chat)).fetchone() if chat is not None else None
    if row is not None:
        if request.path_params.get("pid") not in (None, row["project"]):
            raise _refuse(404, "not_found", "чат не найден")
        if selected is not None and selected != row["engine"]:
            raise _refuse(409, "engine", "чат принадлежит другому помощнику")
        selected = row["engine"]
    if selected == "studio":
        studio_cli.require(request.state.user.id)
    return selected or "claude"


def require_engine(aid: int, engine: str) -> None:
    link = bridge.LINKS.get(aid)
    if engine == "studio" and (link is None or link.hello.get("studio") is not True):
        raise _refuse(409, "unsupported", "Для Studio CLI нужен подключённый мост версии 0.65.0 или новее")
    if link is not None and engine not in link.hello:
        name = {"codex": "Codex", "opencode": "OpenCode", "deepseek": "DeepSeek Harness",
                "antigravity": "Antigravity", "pi": "Pi Coding Agent"}[engine]
        raise _refuse(409, "unsupported", f"обновите мост и установите {name} на компьютере")


def _event(request: Request, agent: sqlite3.Row, kind: str) -> None:
    """Строка истории действующего; новый чат участника — ещё и владельцу компьютера: пометка `MEMBER` вместо
    устройства, без IP и id участника (чужая сессия участника не проходит мимо владельца бесследно)."""
    bridge.record(request.state.user.id, agent["id"], agent["name"], kind, device=bridge.device(request),
                  ip=auth.client_ip(request))
    if kind == "session_start" and agent["user_id"] != request.state.user.id:
        bridge.record(agent["user_id"], agent["id"], agent["name"], kind, device=MEMBER)


@router.post("/agents/{aid}/open", status_code=204)
async def open_agent(aid: int, body: Open, request: Request):
    agent = own_agent(request, aid, shared=True)
    if agent["user_id"] != request.state.user.id:
        await ask(request, aid, "projects")
        return Response(status_code=204)
    try:
        await ask(request, aid, "open", pin=body.pin)
    except HTTPException as e:
        if e.detail["code"] in ("pin", "pin_locked"):
            _event(request, agent, "pin_fail")
        raise
    _event(request, agent, "pin_ok" if body.pin is not None and agent["has_pin"] else "open")
    return Response(status_code=204)


async def open_without_pin(request: Request, agent, call, *, while_locked: bool = False):
    """Фоновая просьба `call()` к компьютеру без PIN (значок «В работе», поиск копий зеркала): на `closed` этого
    компьютера (`agent_id` отказа — `call()` может спрашивать и другие) — открыть его для сессии и повторить.
    Открытие пишет ту же строку `open` истории подключений, что `open_agent`: след новой сессии не зависит от того,
    кто открыл компьютер первым. Чужой компьютер участника совместного проекта не открывается: `open` — только
    владельцу. `agent` — строка с `id`, `name`, `user_id`, `has_pin`; `while_locked` — как у `ask` (фоновое задание
    при запертой студии: синхронизация после хода)."""
    try:
        return await call()
    except HTTPException as error:
        if (error.detail.get("code") != "closed" or getattr(error, "agent_id", None) != agent["id"]
                or agent["has_pin"] or agent["user_id"] != request.state.user.id):
            raise
    await ask(request, agent["id"], "open", quiet=True, passive=True, reply_timeout=5, while_locked=while_locked,
              pin=None)
    _event(request, agent, "open")
    return await call()


def _code_size(data, key):
    size = data.get(key)
    return size if data.get("code_size_version") == 3 and type(size) is int and size >= 0 else None


@router.get("/agents/{aid}/projects")
async def projects(aid: int, request: Request):
    owner = own_agent(request, aid, shared=True)["user_id"] == request.state.user.id
    items = (await ask(request, aid, "projects", refresh=request.query_params.get("refresh") == "true")).get("items")
    mirrors = mirror_groups.project_counts(aid) if owner else {}
    shared = dict(state.DB.execute("SELECT project, count(*) FROM project_members m WHERE agent_id = ? AND "
                                   + project_access.LIVE + " GROUP BY project", (aid, clock.NOW())))
    # участнику — его роль и срок выдачи: наблюдателю страница прячет поле ввода и правку (сервер их и так не пустит)
    grants = {} if owner else {r["project"]: r for r in state.DB.execute(
        "SELECT project, role, expires FROM project_members m WHERE agent_id = ? AND user_id = ? AND "
        + project_access.LIVE, (aid, request.state.user.id, clock.NOW()))}
    # `dir` — настоящий путь папки для ссылок на файлы (протокол §5): только владельцу, как `projects_root`.
    return {"items": [{"pid": i["pid"], "name": i["name"], "shared": i["pid"] in shared,
                       **({"member_count": shared[i["pid"]]} if owner and i["pid"] in shared else {}),
                       **({"mirror_count": copies} if (copies := mirrors.get(i["pid"])) else {}),
                       **({"readonly": grants[i["pid"]]["role"] == "viewer", "expires": grants[i["pid"]]["expires"]}
                          if i["pid"] in grants else {}),
                       **({"dir": folder} if owner and isinstance(folder := i.get("dir"), str)
                          and 0 < len(folder) <= PATH_MAX and not re.search(r"[\x00-\x1f\x7f]", folder) else {}),
                       **({"last_code_bytes": size} if (size := _code_size(i, "last_code_bytes")) is not None else {})}
                      for i in (items if isinstance(items, list) else [])
                      if isinstance(i, dict) and isinstance(i.get("pid"), str) and PID_RE.fullmatch(i["pid"])
                      and isinstance(i.get("name"), str)]}


@router.get("/agents/{aid}/project-roots")
async def project_roots(aid: int, request: Request):
    project_access.owner(request, aid)
    require_capability(aid, "project_create")
    return _relay(await ask(request, aid, "project_roots"))


@router.post("/agents/{aid}/projects", status_code=201)
async def project_create(aid: int, body: NewProject, request: Request):
    project_access.owner(request, aid)
    require_capability(aid, "project_create")
    return _BridgeJSON(await ask(request, aid, "project_create", root=body.root, name=body.name), status_code=201)


@router.get("/agents/{aid}/access", status_code=204)
async def agent_access(aid: int, request: Request):
    """Свежая проверка PIN перед показом снимка; не читает каталоги сессий или файлы."""
    pid = request.query_params.get("project") or request.path_params.get("pid")
    if pid is not None:
        check_pid(pid)
    own_agent(request, aid, shared=True, pid=pid)
    link = bridge.LINKS.get(aid)
    await ask(request, aid, "activity" if link and link.hello.get("project_activity") else "projects", quiet=True,
              **({"project": pid} if pid else {}))
    return Response(status_code=204)


def _time(value) -> float | None:
    """Время из ответа моста: число (не bool, не NaN/Infinity) или None."""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return value if ok else None


def _remote_status(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    counts = {key: count if type(count := value.get(key)) is int and count >= 0 else None
              for key in ("behind", "ahead")}
    state = value.get("state")
    valid = {"current": counts == {"behind": 0, "ahead": 0},
             "behind": counts["behind"] is not None and counts["behind"] > 0 and counts["ahead"] == 0,
             "ahead": counts["ahead"] is not None and counts["ahead"] > 0 and counts["behind"] == 0,
             "diverged": all(count is not None and count > 0 for count in counts.values())}
    if not isinstance(state, str) or not valid.get(state, state in ("missing", "unknown")):
        state = "unknown"
    return {"state": state, **(counts if state not in ("missing", "unknown")
                              else {"behind": None, "ahead": None})}


@router.get("/agents/{aid}/projects/{pid}/summary")
async def project_summary(aid: int, pid: str, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    link = bridge.LINKS.get(aid)
    if link is not None and not link.hello.get("project_summary"):
        raise _refuse(409, "unsupported", "обновите мост на компьютере для сведений о проектах")
    code_size = request.query_params.get("code_size") == "true"
    data = await ask(request, aid, "project_summary", project=pid, code_size=code_size,
                     refresh=request.query_params.get("refresh") == "true",
                     remote=request.query_params.get("remote") == "true")
    result = {key: value if type(value := data.get(key)) is int and value >= 0 else None
              for key in ("findings", "ideas", "changed", "unpushed")}
    if code_size:
        result["code_bytes"] = _code_size(data, "code_bytes")
    if "github" in data:
        result["github"] = _remote_status(data["github"])
    if 'github_checked_at' in data:
        result['github_checked_at'] = _time(data['github_checked_at'])
    if "remotes" in data:
        result["remotes"] = []
        seen = set()
        remotes = data["remotes"]
        for item in remotes[:64] if isinstance(remotes, list) else []:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not 1 <= len(name) <= 128 or name in seen:
                continue
            if any(ord(char) < 32 or ord(char) == 127 for char in name):
                continue
            seen.add(name)
            result["remotes"].append({"name": name, **_remote_status(item)})
    if request.query_params.get("last_message") == "true":
        listing = await ask(request, aid, "chats", project=pid, refresh=request.query_params.get("refresh") == "true")
        rows = listing.get("items")
        # История на компьютере. Мост отдаёт время активности сессии из каталога её агента.
        if isinstance(rows, list):
            stamps = (_time(row.get("modified")) for row in rows if isinstance(row, dict)
                      and isinstance(row.get("chat"), str) and bridge.UUID.fullmatch(row["chat"]))
            latest = max((stamp for stamp in stamps if stamp is not None), default=None)
            if latest is not None or listing.get("complete") is not False:
                result["last_message"] = latest
    return {**result, **({"github_pending": True} if data.get("github_pending") is True else {}),
            "modified": _time(data.get("modified")), "checked_at": _time(data.get("checked_at")),
            "git": data.get("git") if data.get("git") in ("ok", "not_git", "error") else "error"}


def require_capability(aid: int, capability: str):
    link = bridge.LINKS.get(aid)
    if link is not None and link.hello.get(capability) is not True:
        raise _refuse(409, "unsupported", "Обновите мост на компьютере для этой возможности")


class McpSettings(BaseModel):
    config: dict


@router.get("/agents/{aid}/projects/{pid}/mcp")
async def mcp_settings(aid: int, pid: str, request: Request,
                       engine: Literal["claude", "codex", "opencode", "deepseek", "antigravity", "pi"] = "claude"):
    project_access.owner(request, aid)
    check_pid(pid)
    require_capability(aid, "mcp")
    if engine in bridge.ENGINE_FEATURES:
        require_engine_feature(aid, engine, "mcp")
    return _relay(await ask(request, aid, "mcp_get", project=pid, engine=engine))


@router.put("/agents/{aid}/projects/{pid}/mcp")
async def save_mcp_settings(aid: int, pid: str, body: McpSettings, request: Request,
                            engine: Literal["claude", "codex", "opencode", "deepseek", "antigravity", "pi"] = "claude"):
    project_access.owner(request, aid)
    check_pid(pid)
    require_capability(aid, "mcp")
    if engine in bridge.ENGINE_FEATURES:
        require_engine_feature(aid, engine, "mcp")
    if len(json.dumps(body.config, ensure_ascii=True)) > 65536:
        raise _refuse(413, "too_large", "Настройки MCP больше 64 КиБ")
    return _relay(await ask(request, aid, "mcp_save", project=pid, engine=engine, config=body.config))


@router.get("/agents/{aid}/info")
async def computer_info(aid: int, request: Request):
    from computer_info import clean

    own_agent(request, aid)
    require_capability(aid, "computer_info")
    data = await ask(request, aid, "computer_info")
    link = bridge.LINKS.get(aid)
    return _BridgeJSON(clean(data, connection_ip=link.ip if link is not None else None),
                       headers={"Cache-Control": "no-store"})


@router.get('/agents/{aid}/terminal')
async def terminal_info(aid: int, request: Request):
    from terminal_links import clean

    project_access.owner(request, aid)
    require_capability(aid, 'terminal')
    link = bridge.LINKS.get(aid)
    if link is not None and link.hello.get('platform') != 'linux':
        raise _refuse(409, 'unsupported', 'Терминал доступен для компьютера с Linux')
    data = await ask(request, aid, 'terminal_info')
    try:
        links = clean(data)
    except ValueError:
        raise _refuse(502, 'invalid', 'Проверьте адреса терминала в локальном меню моста') from None
    return _BridgeJSON(links, headers={'Cache-Control': 'no-store'})


@router.post("/agents/{aid}/studio-cli/install")
async def install_studio_cli(aid: int, request: Request):
    project_access.owner(request, aid)
    studio_cli.require(request.state.user.id)
    if (link := bridge.LINKS.get(aid)) and "studio_install" not in link.hello:
        raise _refuse(409, "unsupported", "Обновите мост для установки Studio CLI")
    data = await ask(request, aid, "studio_install", studio_allowed=True)
    if data.get("state") not in ("installing", "ready"):
        raise _refuse(502, "invalid", ODD)
    if (link := bridge.LINKS.get(aid)) and not link.hello.get("studio"):
        link.hello["studio_install"] = data["state"]
    return {"state": data["state"]}


@router.get('/agents/{aid}/software')
async def software_versions(aid: int, request: Request, refresh: bool = False, inventory: bool = False):
    from computer_info import software

    own_agent(request, aid)
    require_capability(aid, 'software_versions')
    return _BridgeJSON(software(await ask(request, aid, 'software_versions', refresh=refresh, passive=not refresh),
                                inventory=inventory),
                       headers={'Cache-Control': 'no-store'})


@router.get('/agents/{aid}/self-check')
async def self_check(aid: int, request: Request):
    """Самопроверка моста — только владельцу после PIN; ответ не сохраняется и в журнал не пишется."""
    from computer_info import self_check as clean

    own_agent(request, aid)
    require_capability(aid, 'self_check')
    return _BridgeJSON(clean(await ask(request, aid, 'self_check')), headers={'Cache-Control': 'no-store'})


@router.get('/agents/{aid}/log')
async def agent_log(aid: int, request: Request):
    """Последние строки `agent.log` — ретрансляция владельцу после PIN, без записи в базу и журнал."""
    from computer_info import log_lines

    own_agent(request, aid)
    require_capability(aid, 'agent_log')
    return _BridgeJSON(log_lines(await ask(request, aid, 'agent_log')), headers={'Cache-Control': 'no-store'})


@router.post('/agents/{aid}/software/{tool}/update')
async def software_update(aid: int, tool: str, request: Request, installation: str | None = None, inventory: bool = False):
    from computer_info import INSTALLATION, SOFTWARE, software

    own_agent(request, aid)
    require_capability(aid, 'software_versions')
    if tool not in (*SOFTWARE, 'all'):
        raise _refuse(422, 'invalid', 'неизвестная программа')
    if installation is not None and (tool == 'all' or not INSTALLATION.fullmatch(installation)):
        raise _refuse(422, 'invalid', 'неизвестная установка')
    if installation is not None or tool in ('vscode', 'vscode-insiders'):
        require_capability(aid, 'software_installations')
    if tool == 'all':
        require_capability(aid, 'software_update_all')
    selector = {'installation': installation} if installation is not None else {}
    return _BridgeJSON(software(await ask(request, aid, 'software_update', software=tool, **selector), inventory=inventory),
                       headers={'Cache-Control': 'no-store'})


@router.post('/agents/{aid}/software/cancel')
async def software_update_cancel(aid: int, request: Request, inventory: bool = False):
    from computer_info import software

    own_agent(request, aid)
    require_capability(aid, 'software_versions')
    return _BridgeJSON(software(await ask(request, aid, 'software_update_cancel'), inventory=inventory),
                       headers={'Cache-Control': 'no-store'})


@router.post("/agents/{aid}/update")
async def update_agent(aid: int, request: Request):
    import agents
    import agent_release

    own_agent(request, aid)
    require_capability(aid, "agent_update")
    release = await asyncio.to_thread(agent_release.release, agents.AGENT_ZIP)
    if release is None:
        raise _refuse(409, "no_agent", "архива моста нет на сервере — требуется выкладка")
    return await ask(request, aid, "agent_update", **release)


@router.get("/agents/{aid}/update")
async def agent_update_status(aid: int, request: Request):
    own_agent(request, aid)
    require_capability(aid, "agent_update")
    return _update_status(await ask(request, aid, "agent_update_status"))


@router.delete("/agents/{aid}/update")
async def cancel_agent_update(aid: int, request: Request):
    """«Отменить обновление»: права — как у запуска (владелец, открытый PIN компьютера, CSRF)."""
    own_agent(request, aid)
    require_capability(aid, "agent_update")
    require_capability(aid, "agent_update_cancel")
    return _update_status(await ask(request, aid, "agent_update_cancel"))


def _update_status(data: dict) -> dict:
    """Стадия обновления; `holds` (мост ≥ 0.20.0, только в `waiting`) — что держит ожидание: числа и признак;
    `message` (мост ≥ 0.42.0, только в `failed`) — слова моста об итоге прошлого перехода (откат, неподтверждённый
    запуск, прежний мост не вышел)."""
    result = {"state": data.get("state") if data.get("state") in
              ("idle", "preparing", "waiting", "restarting", "failed") else "failed",
              "version": data.get("version") if isinstance(data.get("version"), str) else None}
    message = data.get("message")
    if result["state"] == "failed" and isinstance(message, str) and 0 < len(message) <= 300:
        result["message"] = message
    holds = data.get("holds")
    if result["state"] == "waiting" and isinstance(holds, dict):
        counts = {key: holds.get(key) for key in ("tasks", "asking", "requests")}
        if all(type(v) is int and 0 <= v <= 10_000 for v in counts.values()) and type(holds.get("desktop")) is bool:
            result["holds"] = {**counts, "desktop": holds["desktop"]}
    return result


@router.post("/agents/{aid}/projects/{pid}/files/suggest")
async def file_suggestions(aid: int, pid: str, body: DiscoveryQuery, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "file_suggestions")
    data = await ask(request, aid, "file_suggestions", project=pid, query=body.query.strip())
    return {"items": [path for path in data.get("items", [])[:50]
                      if isinstance(path, str) and len(path) <= PATH_MAX],
            "complete": data.get("complete") is True, "more": data.get("more") is True}


class FileSearch(DiscoveryQuery):
    path: Any = None             # папка поиска — check_path


@router.post("/agents/{aid}/projects/{pid}/files/search")
async def file_search(aid: int, pid: str, body: FileSearch, request: Request):
    """Строки файлов папки с `query` (мост 0.47.0, `hello.file_search`): запрос и папка — телом POST; найденные
    строки сервер передаёт странице и не хранит, в журнал — только код отказа (`_warn`)."""
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    require_capability(aid, "file_search")
    data = await ask(request, aid, "file_search", project=pid, path=path, query=body.query.strip())
    items = []
    for row in data.get("items", [])[:100] if isinstance(data.get("items"), list) else ():
        if (not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"]
                or type(row.get("line")) is not int
                or row["line"] < 1 or not isinstance(row.get("text"), str)
                or path and not row["path"].startswith(path + "/")):
            continue
        try:
            check_path(row["path"])
        except HTTPException:
            continue
        items.append({"path": row["path"], "line": row["line"], "text": row["text"][:400]})
    return {"items": items, "complete": data.get("complete") is True, "more": data.get("more") is True}


#: имя навыка проекта (`skills.NAME` моста), папки (`skills.FOLDERS`), предел текста — `limits.SKILL_MAX` моста
SKILL_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
SKILL_FOLDERS = (".agents/skills", ".claude/skills")
SKILL_TEXT_MAX = 64 * 1024     # байт UTF-8 текста навыка проекта
SKILLS_MAX = 100                 # строк списка навыков проекта
SKILL_DESCRIPTION_MAX = 200


@router.get("/agents/{aid}/projects/{pid}/skills")
async def project_skills(aid: int, pid: str, request: Request):
    """Навыки папки проекта без текста (мост 0.48.0, `hello.skills`): имя, описание, папка. Старому мосту просьба
    не уходит — 409 `unsupported`; участнику и наблюдателю — как чтение проекта. В журнал — только код отказа."""
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "skills")
    data = await ask(request, aid, "skills", project=pid)
    items = []
    for row in data.get("items") if isinstance(data.get("items"), list) else ():
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or re.fullmatch(SKILL_NAME, row["name"]) is None or row.get("folder") not in SKILL_FOLDERS):
            continue
        description = row.get("description")
        items.append({"name": row["name"], "folder": row["folder"],
                      "description": description[:SKILL_DESCRIPTION_MAX] if isinstance(description, str) else ""})
    return {"items": items[:SKILLS_MAX], "truncated": data.get("truncated") is True or len(items) > SKILLS_MAX}


class ProjectSkill(BaseModel):
    name: str = Field(pattern=SKILL_NAME)
    folder: Literal[".agents/skills", ".claude/skills"]


@router.post("/agents/{aid}/projects/{pid}/skills/text")
async def project_skill_text(aid: int, pid: str, body: ProjectSkill, request: Request):
    """Текст навыка проекта без заголовка: имя — телом POST (строку запроса пишет журнал Apache); текст больше
    `SKILL_TEXT_MAX` байт UTF-8 (предел файла моста) — 502 `bridge`. Текст сервер передаёт странице и не хранит."""
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "skills")
    data = await ask(request, aid, "skill", project=pid, name=body.name, folder=body.folder)
    text = data.get("text")
    if not isinstance(text, str) or len(text.encode("utf-8", "surrogatepass")) > SKILL_TEXT_MAX:
        error = _refuse(502, "bridge", ODD)
        _warn(request, aid, "skill", error)
        raise error
    return {"text": text}


@router.post("/agents/{aid}/projects/{pid}/search")
async def chat_search(aid: int, pid: str, body: DiscoveryQuery, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "chat_search")
    data = await ask(request, aid, "chat_search", project=pid, query=body.query.strip())
    items = []
    for row in data.get("items", [])[:60]:
        if not isinstance(row, dict) or not isinstance(row.get("chat"), str) or row.get("engine", "claude") not in ACCESS:
            continue
        try:
            check_chat(row["chat"])
        except HTTPException:
            continue
        items.append({"chat": row["chat"], "engine": row.get("engine", "claude"),
                      "title": str(row.get("title", ""))[:200],
                      "snippets": [{"text": str(s.get("text", ""))[:400], "role": s.get("role")}
                                   for s in row.get("snippets", [])[:3] if isinstance(s, dict)
                                   and s.get("role") in ("user", "assistant")]})
    return {"items": items, "complete": data.get("complete") is True}


def _search_hits(data: dict) -> list[dict]:
    """Находки `chat_search_all` одного компьютера: только проверенные поля, не больше 60."""
    items = []
    for row in data.get("items", [])[:60]:
        if (not isinstance(row, dict) or not isinstance(row.get("chat"), str) or row.get("engine", "claude") not in ACCESS
                or not isinstance(row.get("project"), str) or PID_RE.fullmatch(row["project"]) is None):
            continue
        try:
            check_chat(row["chat"])
        except HTTPException:
            continue
        items.append({"project": row["project"], "project_name": str(row.get("project_name", ""))[:255],
                      "chat": row["chat"], "engine": row.get("engine", "claude"), "title": str(row.get("title", ""))[:200],
                      "snippets": [{"text": str(s.get("text", ""))[:400], "role": s.get("role")}
                                   for s in row.get("snippets", [])[:3] if isinstance(s, dict)
                                   and s.get("role") in ("user", "assistant")]})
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
            data = await open_without_pin(request, agent, lambda: ask(
                request, agent["id"], "chat_search_all", quiet=True, reply_timeout=SEARCH_WAIT, query=query))
        except HTTPException as error:
            code = error.detail.get("code") if isinstance(error.detail, dict) else None
            return {**out, "state": code if code in ("closed", "offline", "timeout", "busy") else "error"}
        return {**out, "state": "ok", "items": _search_hits(data), "complete": data.get("complete") is True}

    found = await asyncio.gather(*(one(agent) for agent in agents))
    if not _session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    return {"items": found}


@router.get("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_list(aid: int, pid: str, request: Request):
    project_access.owner(request, aid)
    check_pid(pid)
    require_capability(aid, "worktrees")
    return _relay(await ask(request, aid, "worktrees", project=pid))


@router.post("/agents/{aid}/projects/{pid}/worktrees")
async def worktree_create(aid: int, pid: str, body: WorktreeName, request: Request):
    project_access.owner(request, aid)
    check_pid(pid)
    require_capability(aid, "worktrees")
    return _relay(await ask(request, aid, "worktree_create", project=pid, query=body.name))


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
    return _relay(await ask(request, aid, "subagents", project=pid, chat=chat))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/subagent")
async def subagent_history(aid: int, pid: str, chat: str, body: SubagentId, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    require_capability(aid, "subagents")
    _forkable(aid, chat_engine(request, aid, chat))
    return _relay(await ask(request, aid, "subagent_history", project=pid, chat=chat, request_id=body.request_id))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/fork")
async def fork_chat(aid: int, pid: str, chat: str, body: ForkPoint, request: Request):
    agent = own_agent(request, aid)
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
        data = await ask(request, aid, "chat_fork", project=pid, chat=chat, message_id=body.message_id)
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


@router.get("/agents/{aid}/projects/{pid}/chats")
async def chats(aid: int, pid: str, request: Request):
    """Сессии машины с отметками студии; открытые строки `code_chats` проекта без сессии на машине (новый чат
    без хода) — тоже, с `empty: true`, закрытые — нет: сессию, что Claude Code вычистил по сроку, список не
    воскрешает «Новым чатом». Открытые, затем закрытые, внутри — новые сверху."""
    agent = own_agent(request, aid)
    check_pid(pid)
    refresh = request.query_params.get("refresh") == "true" or request.headers.get('x-studio-refresh') == 'true'
    data = await ask(request, aid, "chats", project=pid, refresh=refresh)
    found = data.get("items")
    complete = isinstance(found, list) and data.get("complete") is not False
    marks = {r["session_id"]: r for r in state.DB.execute(
        "SELECT project, session_id, state, created, updated, engine, origin, new_draft FROM code_chats"
        " WHERE agent_id = ? AND user_id = ? AND project = ?",
        (aid, agent["user_id"], pid))}
    include_studio = studio_cli.allowed(request.state.user.id)
    items, seen = [], set()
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
            state.DB.execute("UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ? AND session_id = ?",
                             (aid, pid, i["chat"]))
        items.append({"chat": i["chat"], "engine": mark["engine"] if mark is not None else engine,
                      "title": title if isinstance(title, str) else None,
                      "created": _time(i.get("created")), "modified": _time(i.get("modified")),
                      "origin": "studio" if i.get("tag") == "studio" or (mark is not None and mark["origin"] == "studio") else "other",
                      "state": mark["state"] if mark is not None else "open", "running": bool(i.get("running")),
                      "asking": bool(i.get("asking")),
                      **({"queue_paused": True} if i.get("running") and i.get("queue_paused") is True else {})})
    for chat, mark in marks.items():
        if mark["engine"] == "studio" and not include_studio:
            continue
        if chat not in seen and mark["project"] == pid and mark["state"] == "open":
            empty = mark["new_draft"] and complete
            items.append({"chat": chat, "engine": mark["engine"], "title": None, "created": mark["created"], "modified": mark["updated"],
                          "origin": "studio", "state": mark["state"], "running": False, "asking": False,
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
        await ask(request, aid, "history", project=pid, chat=chat, before=None, limit=1)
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
    await ask(request, aid, "chat_rename", project=pid, chat=chat, title=title)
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
        listed = (await ask(request, aid, "chats", project=pid)).get("items")
        if not any(isinstance(i, dict) and i.get("chat") == chat and i.get("tag") == "studio"
                   for i in (listed if isinstance(listed, list) else [])):
            raise _refuse(409, "not_studio", "удалить можно только сессию, начатую в Студии")
    try:
        await ask(request, aid, "chat_delete", quiet=True, project=pid, chat=chat)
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
        data = await ask(request, aid, "history", quiet=True, project=pid, chat=chat, before=before,
                         limit=HISTORY_TAIL if before is None else HISTORY_PAGE)
        return _relay({**data, **({"attention": attention} if attention else {})})
    except HTTPException as e:
        if _new_chat(request, aid, pid, chat, e):
            return {"items": [], "start": 0, "total": 0}
        _warn(request, aid, "history", e)
        raise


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


# ---- ход: поток, наблюдение, карточки, остановка ------------------------------------------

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
    return _relay(await ask(request, aid, "state", project=pid, chat=chat, model=body.model,
                            effort=body.effort, access=body.access, **_agent_settings(aid, engine, body)))


def _agent_settings(aid, engine, body):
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

SSE_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


def _without_overlay(data: dict) -> dict:
    """Проекция для участника: та же очередь событий может читаться владельцем."""
    result = {k: v for k, v in data.items() if k != "overlay"}
    if isinstance(settings := result.get("settings"), dict):
        result["settings"] = {k: v for k, v in settings.items() if k != "overlay"}
    return result


def _sse(event: str, data: dict) -> str:
    """Строка SSE; данные — ASCII-JSON (одинокий суррогат из JSON моста уронил бы поток), NaN — ValueError."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=True, allow_nan=False)}\n\n"


def _session_open(digest: str, while_locked: bool = False) -> bool:
    """Сессия студии жива и не заперта — как её видит `auth.guard` (без продления). `while_locked` — фоновое
    задание, начатое незапертой сессией (передача зеркала): блокировка экрана его не обрывает, выход, истёкшая
    сессия и отключённая учётка — обрывают."""
    row = state.DB.execute("SELECT u.disabled, s.expires FROM sessions s"
                           " JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (digest,)).fetchone()
    now = clock.NOW()
    return (row is not None and not row["disabled"] and row["expires"] > now
            and (while_locked or not lock_policy.locked(digest, "code")))


def _stream_open(digest: str, access: tuple[int, str] | None) -> bool:
    if not _session_open(digest):
        return False
    if access is None:
        return True
    row = state.DB.execute("SELECT user_id FROM sessions WHERE digest = ?", (digest,)).fetchone()
    try:
        project_access.agent(row[0], *access)
        return True
    except HTTPException:
        return False


async def _events(q: bridge.Watch, first: tuple[str, dict] | None, live: bool, digest: str,
                  access: tuple[int, str] | None = None, *, studio=False):
    """События SSE из очереди наблюдателя: `event: <k>`, данные — событие без `k`; без событий `PING_SEC` —
    `: ping`. Конец — `done`, `offline` (канал пропал: ход на мосте, может, и жив, но вестей не будет), `online`
    (канал появился — поток, что ждал компьютер) или `closed` (сессия студии заперлась, отперлась, вышла или истекла). После отпирания доступ к компьютеру
    проверяется заново; оставшийся срок PIN сохраняется. Свою сессию поток сверяет на каждом тике пинга
    и на событиях не чаще `CHECK_SEC`.
    Поток `live` до первого `snapshot` пропускает прочие события: мост шлёт снимок после них, они в нём есть."""
    if (studio and not studio_cli.allowed(q.user_id)
            or (access is not None or first and first[0] == "unsent") and not _stream_open(digest, access)):
        yield _sse("closed", {})
        return
    if first is not None:
        k, data = first
        yield _sse(k, _without_overlay(data) if access is not None else data)
    waiting, checked = live, clock.NOW()
    while True:
        try:
            kind, e = await asyncio.wait_for(q.get(), PING_SEC)
        except TimeoutError:
            kind, e = "ping", None
        now = clock.NOW()
        if access is not None or kind == "ping" or (kind == "ev" and now - checked >= CHECK_SEC):
            checked = now
            if not _stream_open(digest, access) or studio and not studio_cli.allowed(q.user_id):
                kind = "closed"
        if kind == "ping":
            yield ": ping\n\n"
            continue
        if kind in ("offline", "online", "closed"):
            yield _sse(kind, {})
            return
        k = e["k"]
        if waiting and k not in ("snapshot", "done"):
            continue
        try:
            data = {name: value for name, value in e.items() if name != "k"}
            if k == "done" and "unsent" in data:
                data["unsent"] = _unsent(data["unsent"], q.user_id)
            line = _sse(k, _without_overlay(data) if access is not None and k in ("settings", "snapshot") else data)
        except (ValueError, RecursionError):          # NaN или Infinity в событии моста — не JSON
            if k != "done":
                continue
            line = _sse("done", {})
        waiting = False
        yield line
        if k == "done":
            return


class _Watch(StreamingResponse):
    """Поток SSE чата для одного наблюдателя. Очередь снимает сам ответ, а не finally генератора: отмена может
    застать ответ в `send` или ещё до первого куска (тела генератора не было вовсе) — как `chat._EventStream`."""

    def __init__(self, aid: int, chat: str, q: bridge.Watch, digest: str, first: tuple[str, dict] | None = None,
                 live: bool = False, pid: str | None = None, studio=False):
        owner = state.DB.execute("SELECT a.user_id = s.user_id FROM agents a JOIN sessions s ON s.digest = ?"
                                 " WHERE a.id = ?", (digest, aid)).fetchone()
        access = (aid, pid) if pid and (owner is None or not owner[0]) else None
        studio = studio or state.DB.execute("SELECT 1 FROM code_chats WHERE agent_id=? AND project=? AND session_id=? AND engine='studio'",
                                            (aid, pid, chat)).fetchone() is not None
        super().__init__(_events(q, first, live, digest, access, studio=studio),
                         media_type="text/event-stream", headers=SSE_HEADERS)
        self.aid, self.chat, self.q = aid, chat, q

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            bridge.unwatch(self.aid, self.chat, self.q)
            await self.body_iterator.aclose()


def _unsent(items, user_id):
    if not isinstance(items, list):
        return []
    return [{"id": item["id"], "text": item["text"],
             **({"input_text": item["input_text"], "version": item["version"]}
                if type(item.get("version")) is int and isinstance(item.get("input_text"), str)
                and not bridge.SURROGATE.search(item["input_text"]) else {}),
             **({"uncertain": True} if item.get("uncertain") is True else {}),
             **({"attachments": item["attachments"]} if type(item.get("attachments")) is int
                and 0 < item["attachments"] <= 200 else {})} for item in items[:200]
            if isinstance(item, dict) and item.get("actor", user_id) == user_id
            and isinstance(item.get("id"), str) and re.fullmatch(r"[0-9a-f]{16}", item["id"])
            and isinstance(item.get("text"), str) and not bridge.SURROGATE.search(item["text"])]


async def _idle(unsent, digest, access):
    if unsent:
        if not _stream_open(digest, access):
            yield _sse("closed", {})
            return
        yield _sse("unsent", {"unsent": unsent})
    yield _sse("idle", {})


def _window(request: Request) -> str | None:
    """Id окна страницы наблюдателя (`X-Studio-Window`); не того вида — без него (отказ скажет `ask`)."""
    window = request.headers.get("x-studio-window")
    return window if window is not None and re.fullmatch(r"[0-9a-f]{32}", window) else None


async def _watched(request: Request, aid: int, chat: str, op: str, *, quiet: bool = False,
                   **args) -> tuple[bridge.Watch, dict]:
    """Очередь наблюдателя (с признаком сессии запроса) — до просьбы: события хода идут сразу за ответом моста
    и не должны пройти мимо. Отказ — очередь прочь."""
    q = bridge.watch(aid, chat, bridge.tag(request.state.digest), request.state.user.id, _window(request), args["project"])
    try:
        return q, await ask(request, aid, op, quiet=quiet, chat=chat, **args)
    except BaseException:
        bridge.unwatch(aid, chat, q)
        raise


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
    if engine != "claude":
        require_engine(aid, engine)
    opencode_settings = _agent_settings(aid, engine, body)
    if body.access is not None and body.access not in ACCESS[engine]:
        raise _refuse(422, "access", "такого режима доступа нет у помощника")
    if engine in bridge.ENGINE_FEATURES and body.access not in (None, "default"):
        require_engine_feature(aid, engine, "rights")
        if body.access == "danger-full-access":
            project_access.owner(request, aid)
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
    key = (request.state.user.id, aid, chat, body.request_id) if body.request_id is not None else None
    if (prior := await _prior(key)) is not None:
        return _repeated(request, aid, *prior)
    if op == "steer":
        receipt = hashlib.sha256(json.dumps(key).encode()).hexdigest() if key and link and link.hello.get("steer_receipts") else None
        return _relay(await _first(key, op, ask(request, aid, "steer", project=pid, chat=chat, text=body.text,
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
        data = await _first(key, op, ask(request, aid, "turn", chat=chat, project=pid, text=body.text,
                                         model=body.model, effort=body.effort,
                                         **opencode_settings,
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
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    if any(not re.fullmatch(r"[0-9a-f]{16}", item) for item in body.items):
        raise _refuse(422, "invalid", BAD_BODY)
    link = bridge.LINKS.get(aid)
    if link and link.hello.get("unsent_recovery"):
        await ask(request, aid, "unsent_ack", project=pid, chat=chat, items=body.items, passive=True,
                  **({"versions": body.versions} if body.versions else {}))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/queue/pause")
async def queue_pause(aid: int, pid: str, chat: str, body: QueuePause, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    require_capability(aid, "queue_edit")
    return _relay(await ask(request, aid, "queue_pause", project=pid, chat=chat, paused=body.paused))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/queue")
async def queue_edit(aid: int, pid: str, chat: str, body: QueueEdit, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    require_capability(aid, "queue_edit")
    return _relay(await ask(request, aid, "queue_edit", project=pid, chat=chat, **body.model_dump()))


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/claim")
async def claim(aid: int, pid: str, chat: str, body: Claim, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    project_access.editable(request, aid, pid)
    link = bridge.LINKS.get(aid)
    if link is not None and not link.hello.get("chat_control"):
        raise _refuse(409, "unsupported", "Обновите мост для переноса управления сессией")
    return _relay(await ask(request, aid, "claim", project=pid, chat=chat, fork=body.fork))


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
        return StreamingResponse(_idle(unsent, request.state.digest, (aid, pid)), media_type="text/event-stream",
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
    await ask(request, aid, "answer", project=pid, chat=chat, request_id=body.request_id, decision=body.decision,
              message=body.message, answers=body.answers, **watched)
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/stop", status_code=204)
async def stop(aid: int, pid: str, chat: str, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    await ask(request, aid, "stop", project=pid, chat=chat)
    return Response(status_code=204)


# ---- файлы, правка, просмотр PDF, git -----------------------------------------------------

BAD_PATH = "неверный путь"
BAD_BODY = "неверный запрос"
TOO_LARGE = "файл больше 2 МиБ"
TOO_LARGE_RAW = "файл больше 10 МиБ"
NOT_PDF = "это не PDF"
NO_PAGE = "нет такой страницы"
#: последний открытый PDF пользователя: (ключ (aid, pid, path, сессия), байты, страниц, время) — листание
#: не тянет файл с машины на каждую страницу; срок — PDF_TTL_SEC от загрузки (чистит каждый маршрут раздела,
#: `own_agent`), сессия заперлась или отперлась — сразу (`bridge.forget` → `_forget_pdf`)
PDFS: dict[int, tuple[tuple, bytes, int, float]] = {}
#: PDFium раздела — не больше PDF_RENDERS потоков: очередь за замком `ocr_render.PDFIUM` ждёт на цикле событий
#: и не занимает потоки общего пула `to_thread` (шара, выгрузка, распознавание)
RENDERS = asyncio.Semaphore(PDF_RENDERS)


def _expire_pdfs() -> None:
    now = clock.NOW()
    for user, kept in list(PDFS.items()):
        if now - kept[3] >= PDF_TTL_SEC:
            del PDFS[user]


def _forget_pdf(user_id: int, session: str) -> None:
    kept = PDFS.get(user_id)
    if kept is not None and kept[0][3] == session:
        del PDFS[user_id]


bridge.FORGET_HOOKS.append(_forget_pdf)
bridge.FORGET_HOOKS.append(code_visualizations.forget)


class PathBody(BaseModel):
    path: Any = None             # вид — check_path: свой 422 `path`, не общий FastAPI


class TextReadBody(PathBody):
    preview: bool = False


class VisualizationBody(BaseModel):
    source: str = Field(min_length=1, max_length=PATH_MAX, pattern=r"^[^\x00-\x1f\x7f]+$")
    external_libraries: bool = False


@router.post("/agents/{aid}/projects/{pid}/visualization")
async def visualization(aid: int, pid: str, body: VisualizationBody, request: Request):
    agent = own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "visualizations")
    raster = body.source.lower().endswith(code_visualizations.IMAGE_SUFFIXES)
    if raster:
        require_capability(aid, 'visualization_images')
    # Мост до `hello.visualization_scope` открывает участнику и общий каталог визуализаций Codex с HTML всех
    # проектов владельца: ему — только относительный путь, файл внутри проекта (протокол §17).
    if agent["user_id"] != request.state.user.id and re.match(r"[A-Za-z]:|[\\/]", body.source):
        require_capability(aid, "visualization_scope")
    data = await ask(request, aid, "visualization", project=pid, source=body.source)
    if raster:
        image = data.get('image')
        if not isinstance(image, dict):
            raise _refuse(502, 'bridge', ODD)
        if isinstance(image.get('data'), str) and len(image['data']) > (IMAGE_MAX + 2) // 3 * 4:
            raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
        raw, mime = await asyncio.to_thread(_image_bytes, image, max_bytes=IMAGE_MAX)
        # _image_bytes проверил и base64 (включая алфавит), и изображение; повторное кодирование не нужно.
        text = '<img alt="Визуализация" style="max-width:100%;height:auto" src="data:' + mime + ';base64,' + image['data'] + '">'
        own_agent(request, aid)
        if not _session_open(request.state.digest):
            raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    else:
        text = _strings(data, "text")["text"]
    if not raster:
        try:
            size = len(text.encode('utf-8'))
        except UnicodeEncodeError:
            raise _refuse(502, "bridge", ODD) from None
        if size > code_visualizations.MAX_BYTES:
            raise _refuse(413, "too_large", "Визуализация больше 10 МиБ")
    token = code_visualizations.keep(request.state.user.id, bridge.tag(request.state.digest), aid, pid, text,
                                     source='' if raster else body.source, external=body.external_libraries and not raster)
    return {"token": token}


@router.get("/agents/{aid}/projects/{pid}/visualization/{token}")
async def visualization_frame(aid: int, pid: str, token: str, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    code_visualizations.expire()
    kept = code_visualizations.VIEWS.get(request.state.user.id)
    session = bridge.tag(request.state.digest)
    if not kept or kept[:4] != (token, session, aid, pid):
        raise _refuse(404, "not_found", "Визуализация закрыта — откройте её заново")
    # Cached HTML must not bypass the computer's PIN or a lost link.
    projects = await ask(request, aid, "projects")
    fragment, source = kept[4:6]
    if source is None:
        from my_files import web_preview

        own_agent(request, aid)
        if not _session_open(request.state.digest) or code_visualizations.VIEWS.get(request.state.user.id) is not kept:
            raise _refuse(404, "not_found", "Визуализация закрыта — откройте её заново")
        return web_preview(fragment)
    images = []
    if source:
        project_dir = next((row['dir'] for row in projects.get('items', []) if isinstance(row, dict)
                            and row.get('pid') == pid and isinstance(row.get('dir'), str)), '')
        fragment, references = await asyncio.to_thread(code_visualizations.relative_images, fragment, source,
                                                       project_dir, PATH_MAX)
        remaining = code_visualizations.MAX_IMAGE_BYTES
        for path, urls in references.items():
            try:
                data = await ask(request, aid, 'raw', project=pid, path=check_path(path), quiet=True, passive=True)
                raw, mime = await asyncio.to_thread(_image_bytes, data, max_bytes=min(IMAGE_MAX, remaining))
            except HTTPException as error:
                if error.detail['code'] not in ('not_found', 'outside', 'invalid', 'path', 'too_large', 'not_image'):
                    raise
                continue
            remaining -= len(raw)
            images.append((urls, f'data:{mime};base64,{data["data"]}'))
            if not remaining:
                break
        if images:
            await ask(request, aid, 'projects', passive=True)
    document = await asyncio.to_thread(code_visualizations.document, fragment, images)
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    if code_visualizations.VIEWS.get(request.state.user.id) is not kept:
        raise _refuse(404, 'not_found', 'Визуализация закрыта — откройте её заново')
    return Response(document, media_type="text/html", headers={
        "Content-Security-Policy": code_visualizations.frame_policy(kept[6]), "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store"})


@router.post("/agents/{aid}/projects/{pid}/files/web-preview")
async def project_web_preview(aid: int, pid: str, body: PathBody, request: Request):
    from my_files import web_document

    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    if not path.lower().endswith((".html", ".htm", ".svg")):
        raise _refuse(422, "invalid", "Не удалось открыть предпросмотр файла")
    result = await ask(request, aid, "read", project=pid, path=path)
    text = _strings(result, "text")["text"]
    try:
        if len(text.encode("utf-8")) > media.WEB_PREVIEW_MAX:
            raise _refuse(413, "too_large", TOO_LARGE)
    except UnicodeEncodeError:
        raise _refuse(502, "bridge", ODD) from None
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    document = web_document("svg" if path.lower().endswith(".svg") else "html", text)
    token = code_visualizations.keep(request.state.user.id, bridge.tag(request.state.digest), aid, pid, document, source=None)
    return {"token": token, "text": text, "version": result.get("version")}


class PdfPage(PathBody):
    page: StrictInt = Field(ge=1)


class FileOperation(PathBody):
    operation: Literal["create_file", "create_dir", "move", "delete"]
    destination: Any = None


class FileSelection(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=100)
    directories: list[str] = Field(default_factory=list, max_length=100)


def check_path(path: object) -> str:
    """Путь внутри проекта (протокол §6): `""` — корень, иначе части через `/` — без пустых, `.` и `..`, без `\\`,
    управляющих знаков и одиноких суррогатов, не длиннее PATH_MAX. Иное — 422 `path` до моста."""
    if (isinstance(path, str) and len(path) <= PATH_MAX and "\\" not in path
            and not any(unicodedata.category(c) in ("Cc", "Cs") for c in path)
            and (path == "" or all(p not in ("", ".", "..") for p in path.split("/")))):
        return path
    raise _refuse(422, "path", BAD_PATH)


def _strings(data: dict, *names: str) -> dict:
    """Поля ответа моста, которые страница берёт строками; не строка — мост ответил непонятно."""
    if not all(isinstance(data.get(n), str) for n in names):
        raise _refuse(502, "bridge", ODD)
    return {n: data[n] for n in names}


@router.post("/agents/{aid}/projects/{pid}/files")
async def files(aid: int, pid: str, body: PathBody, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    return _relay(await ask(request, aid, "files", project=pid, path=check_path(body.path)))


@router.post("/agents/{aid}/projects/{pid}/files/stats")
async def file_stats(aid: int, pid: str, body: PathBody, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    link = bridge.LINKS.get(aid)
    if link is not None and not link.hello.get("file_stats"):
        raise _refuse(409, "unsupported", "обновите мост на компьютере для подсчёта всех подпапок")
    data = await ask(request, aid, "file_stats", project=pid, path=path)
    items = data.get("items")
    if not isinstance(items, list) or not items or len(items) > 5000:
        raise _refuse(502, "bridge", ODD)
    result = []
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or (path and item["path"] != path and not item["path"].startswith(path + "/"))
                or not all(type(item.get(key)) is int and item[key] >= 0 for key in ("size", "files", "folders"))):
            raise _refuse(502, "bridge", ODD)
        try:
            check_path(item["path"])
        except HTTPException:
            raise _refuse(502, "bridge", ODD) from None
        result.append({key: item[key] for key in ("path", "size", "files", "folders")}
                      | {"complete": item.get("complete") is True})
    if not any(item["path"] == path for item in result):
        raise _refuse(502, "bridge", ODD)
    return {"items": result, "complete": data.get("complete") is True and all(item["complete"] for item in result),
            "skipped_links": data.get("skipped_links") if type(data.get("skipped_links")) is int and data["skipped_links"] >= 0 else 0,
            "checked_at": _time(data.get("checked_at"))}


@router.post("/agents/{aid}/projects/{pid}/files/operate", status_code=204)
async def file_operation(aid: int, pid: str, body: FileOperation, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    destination = check_path(body.destination) if body.destination is not None else None
    if not path or (body.operation == "move") != (destination is not None) or destination == "":
        raise _refuse(422, "invalid", BAD_BODY)
    project_access.editable(request, aid, pid)      # наблюдателю — 403 `readonly`, не `unsupported` старого моста
    require_capability(aid, "file_operations")
    await ask(request, aid, "file_operation", project=pid, operation=body.operation, path=path,
              destination=destination)
    # Перенос/удаление PDF не оставляет старую копию в кэше просмотра.
    _forget_pdf(request.state.user.id, bridge.tag(request.state.digest))
    return Response(status_code=204)


@router.put("/agents/{aid}/projects/{pid}/files/upload", status_code=204)
async def file_upload(aid: int, pid: str, request: Request):
    """Файл с устройства в папку проекта (мост 0.47.0, `hello.file_upload`): тело — сами байты до RAW_MAX, путь от
    корня проекта — заголовком `X-Studio-Name` (encodeURIComponent; строку запроса пишет журнал Apache). Занятое имя —
    409 `exists`; `X-Studio-Replace: 1` — замена существующего файла после подтверждения на странице."""
    own_agent(request, aid)
    check_pid(pid)
    project_access.editable(request, aid, pid)      # наблюдателю — 403 `readonly` до чтения тела
    try:
        path = check_path(unquote(request.headers.get("x-studio-name", ""), errors="strict"))
    except UnicodeDecodeError:
        raise _refuse(422, "path", BAD_PATH) from None
    if not path:
        raise _refuse(422, "path", BAD_PATH)
    require_capability(aid, "file_upload")
    raw = await auth.small_body(request, RAW_MAX)
    if raw is None:
        raise _refuse(413, "too_large", TOO_LARGE_RAW)
    parts = {}
    if "x-studio-transfer" in request.headers:
        require_capability(aid, "file_upload_parts")
        token = request.headers["x-studio-transfer"]
        span = re.fullmatch(r"bytes (\d{1,10})-(\d{1,10})/(\d{1,10})", request.headers.get("content-range", ""))
        if (not re.fullmatch("[a-f0-9]{32}", token) or not span or not raw or
                request.headers.get("x-studio-replace") or own_agent(request, aid)["user_id"] != request.state.user.id):
            raise _refuse(422, "invalid", BAD_BODY)
        offset, end, total = map(int, span.groups())
        if end != offset + len(raw) - 1 or end >= total or total > 2 << 30:
            raise _refuse(422, "invalid", BAD_BODY)
        parts = {"transfer": token, "offset": offset, "total": total}
    await ask(request, aid, "file_upload", project=pid, path=path, data=base64.b64encode(raw).decode("ascii"),
              replace=request.headers.get("x-studio-replace") == "1",
              reply_timeout=60 if parts and end + 1 == total else None, **parts)
    _forget_pdf(request.state.user.id, bridge.tag(request.state.digest))
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/files/download")
async def file_download(aid: int, pid: str, body: PathBody, request: Request):
    """Файл проекта до RAW_MAX вложением (просьба `raw`): путь — телом POST, имя — только в `Content-Disposition`
    (`media.disposition`); байты в памяти сервера не остаются."""
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    if not path:
        raise _refuse(422, "path", BAD_PATH)
    raw = await asyncio.to_thread(_raw_bytes, await ask(request, aid, "raw", project=pid, path=path))
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    return Response(raw, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(path.rsplit("/", 1)[-1]), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


def _file_archive_names(names):
    # Эти имена попадут в ZIP: двоеточие Windows трактует как диск или поток файла.
    return media._entry_names([{"download_name": name.replace(":", "_").rstrip(" .")} for name in names])


async def _selected_zip(request, aid, pid, paths, directories):
    entry_limit = 1000
    names = _file_archive_names([path.rsplit("/", 1)[-1] for path in paths])
    pending = list(reversed([(path, name, path in directories) for path, name in zip(paths, names, strict=True)]))
    count = len(pending)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        while pending:
            path, name, directory = pending.pop()
            if directory:
                listing = await ask(request, aid, "files", project=pid, path=path)
                children = listing.get("items")
                if not isinstance(children, list):
                    raise _refuse(502, "bridge", ODD)
                if listing.get("truncated") or count + len(children) > entry_limit:
                    raise _refuse(413, "too_large", "В архиве больше 1000 файлов и папок")
                if any(not isinstance(child, dict) or not isinstance(child.get("name"), str)
                       or not child["name"] or "/" in child["name"] or type(child.get("dir")) is not bool
                       for child in children):
                    raise _refuse(502, "bridge", ODD)
                count += len(children)
                child_names = _file_archive_names([child["name"] for child in children])
                entries = [(check_path(f"{path}/{child['name']}"), f"{name}/{child_name}", child["dir"])
                           for child, child_name in zip(children, child_names, strict=True)]
                pending.extend(reversed(entries))
                archive.writestr(name + "/", b"")
                continue
            data = await ask(request, aid, "raw", project=pid, path=path)
            raw = await asyncio.to_thread(_raw_bytes, data)
            if output.tell() + len(raw) > 64 << 20:
                raise _refuse(413, "too_large", "Архив выбранных файлов больше 64 МиБ")
            archive.writestr(name, raw)
    if output.tell() > 64 << 20:
        raise _refuse(413, "too_large", "Архив выбранных файлов больше 64 МиБ")
    return output.getvalue()


@router.post("/agents/{aid}/projects/{pid}/files/archive")
async def file_archive(aid: int, pid: str, body: FileSelection, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    paths = list(dict.fromkeys(check_path(path) for path in body.paths))
    directories = {check_path(path) for path in body.directories}
    if not all(paths) or not directories.issubset(paths) or len({path.rpartition("/")[0] for path in paths}) != 1:
        raise _refuse(422, "path", BAD_PATH)
    try:
        async with asyncio.timeout(45):
            output = await _selected_zip(request, aid, pid, paths, directories)
    except TimeoutError:
        raise _refuse(504, "timeout", "Подготовка архива заняла слишком много времени") from None
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    return Response(output, media_type="application/zip", headers={
        "Content-Disposition": media.disposition("files.zip"), "Cache-Control": "no-store"})


@router.post("/agents/{aid}/projects/{pid}/read")
async def read(aid: int, pid: str, body: TextReadBody, request: Request):
    """Чтение — POST: путь только в теле (строку запроса пишет журнал Apache)."""
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    link = bridge.LINKS.get(aid)
    preview = body.preview and link is not None and link.hello.get("file_read_parts")
    try:
        data = await ask(request, aid, "read", project=pid, path=path, quiet=bool(preview))
    except HTTPException as error:
        if not preview or error.status_code != 413:
            raise
        if PREVIEW_SLOTS.locked():
            raise _refuse(429, "busy", "Дождитесь завершения предпросмотра")
        try:
            async with PREVIEW_SLOTS, asyncio.timeout(90):
                return await _text_preview(request, aid, pid, path)
        except TimeoutError:
            raise _refuse(504, "timeout", "Подготовка предпросмотра заняла слишком много времени") from None
        except HTTPException as exc:
            if exc.status_code == 413 and isinstance(exc.detail, dict):
                exc.detail["max_bytes"] = FILE_PREVIEW_MAX
            raise
    return _strings(data, "text", "version")


async def _text_preview(request: Request, aid: int, pid: str, path: str) -> Response:
    """Собирает один снимок файла по частям, проверяет UTF-8 и отдаёт исходные байты без JSON."""
    content = bytearray()
    decoder = codecs.getincrementaldecoder("utf-8")()
    snapshot = None
    size = None

    def append(encoded, count):
        try:
            chunk = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise _refuse(502, "bridge", ODD) from None
        if len(chunk) != count:
            raise _refuse(502, "bridge", ODD)
        if b"\0" in chunk:
            raise _refuse(415, "binary", "двоичный файл")
        try:
            decoder.decode(chunk, final=len(content) + count == size)
        except UnicodeDecodeError:
            raise _refuse(415, "binary", "двоичный файл") from None
        content.extend(chunk)

    while size is None or len(content) < size:
        if await request.is_disconnected():
            return Response(status_code=499)
        part = await ask(request, aid, "read_part", project=pid, path=path, offset=len(content), expected=snapshot)
        fields = _strings(part, "data", "snapshot")
        if size is None:
            size = part.get("size")
            snapshot = fields["snapshot"]
            if type(size) is not int or not 0 <= size <= FILE_PREVIEW_MAX or not re.fullmatch(r"[0-9a-f]{64}", snapshot):
                raise _refuse(502, "bridge", ODD)
        count = min(size - len(content), FILE_PREVIEW_CHUNK)
        if part.get("size") != size or fields["snapshot"] != snapshot or len(fields["data"]) != ((count + 2) // 3) * 4:
            raise _refuse(502, "bridge", ODD)
        await asyncio.to_thread(append, fields["data"], count)
    return Response(memoryview(content), media_type="text/plain",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/agents/{aid}/projects/{pid}/file")
async def save(aid: int, pid: str, request: Request):
    """Правка: тело читается с пределом FILE_BODY_MAX, текст — до FILE_MAX байтов UTF-8; мост пишет, только если
    `version` совпал с нынешним (иначе 409 `conflict` с нынешним `version`)."""
    own_agent(request, aid)
    check_pid(pid)
    raw = await auth.small_body(request, FILE_BODY_MAX)
    if raw is None:
        raise _refuse(413, "too_large", TOO_LARGE)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise _refuse(422, "invalid", BAD_BODY)
    path = check_path(body.get("path"))
    text, version = body.get("text"), body.get("version")
    if not isinstance(text, str) or not isinstance(version, str):
        raise _refuse(422, "invalid", BAD_BODY)
    try:
        size = len(text.encode())
    except UnicodeEncodeError:                # одинокий суррогат из JSON — в UTF-8 его нет
        raise _refuse(422, "invalid", BAD_BODY) from None
    if size > FILE_MAX:
        raise _refuse(413, "too_large", TOO_LARGE)
    data = await ask(request, aid, "save", project=pid, path=path, text=text, version=version)
    return _strings(data, "version")


def _raw_bytes(data: dict) -> bytes:
    """Файл из ответа `raw`: не больше RAW_MAX (предел протокола держит и мост) — иначе 413 `too_large`. Зовётся
    в потоке (`_pdf_load` / `_image_bytes`): раскодировать до 14 МиБ base64 — десятки миллисекунд."""
    text = data.get("data")
    if isinstance(text, str) and len(text) > (RAW_MAX + 2) // 3 * 4:          # не раскодировать заведомо лишнее
        raise _refuse(413, "too_large", TOO_LARGE_RAW)
    try:
        raw = base64.b64decode(text, validate=True)
    except (TypeError, ValueError):           # не строка, не ASCII, не base64 (binascii.Error — ValueError)
        raise _refuse(502, "bridge", ODD) from None
    if len(raw) > RAW_MAX:
        raise _refuse(413, "too_large", TOO_LARGE_RAW)
    return raw


def _pdf_bytes(data: dict) -> bytes:
    raw = _raw_bytes(data)
    if not raw.startswith(b"%PDF-"):
        raise _refuse(415, "not_pdf", NOT_PDF)
    return raw


def _image_bytes(data: dict, *, max_bytes: int | None = None) -> tuple[bytes, str]:
    raw = _raw_bytes(data)
    if max_bytes is not None and len(raw) > max_bytes:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    try:
        with Image.open(io.BytesIO(raw)) as image:
            mime = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}.get(image.format)
            if not mime:
                raise _refuse(415, 'not_image', 'Формат изображения не поддерживается')
            if image.width * image.height > 16_000_000:
                raise _refuse(413, 'too_large', 'Изображение больше 16 мегапикселей')
            image.verify()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        # больше MAX_IMAGE_PIXELS Pillow, то есть и 16 Мп; предупреждение — ошибка, если фильтр
        # catch_warnings копии image_upload остался на процесс от перекрывшихся потоков
        raise _refuse(413, 'too_large', 'Изображение больше 16 мегапикселей') from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise _refuse(415, 'not_image', 'Изображение не читается') from None
    return raw, mime


@router.post('/agents/{aid}/projects/{pid}/image')
async def file_image(aid: int, pid: str, body: PathBody, request: Request):
    """A project image, memory only; paths stay in the POST body behind the normal PIN/session guards."""
    own_agent(request, aid)
    check_pid(pid)
    data = await ask(request, aid, 'raw', project=pid, path=check_path(body.path))
    raw, mime = await asyncio.to_thread(_image_bytes, data)
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    return Response(raw, media_type=mime)


@router.post('/agents/{aid}/projects/{pid}/chats/{chat}/image')
async def history_image(aid: int, pid: str, chat: str, body: HistoryImage, request: Request):
    """Байты изображения принадлежащего чату сообщения; история и пути на сервере не сохраняются."""
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    require_capability(aid, 'history_images')
    data = await ask(request, aid, 'history_image', project=pid, chat=chat,
                     message_id=body.message_id, index=body.index, passive=True)
    if isinstance(data.get('data'), str) and len(data['data']) > (IMAGE_MAX + 2) // 3 * 4:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    raw, mime = await asyncio.to_thread(_image_bytes, data)
    if len(raw) > IMAGE_MAX:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    return Response(raw, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def _pdf_load(data: dict) -> tuple[bytes, int]:
    raw = _pdf_bytes(data)
    return raw, ocr_render.pdf_page_count(raw)


async def _pdfium(fn, *args):
    """PDFium — в потоке (замок `ocr_render.PDFIUM` держит он сам), не больше PDF_RENDERS сразу: страница
    300 DPI — десятые доли секунды."""
    try:
        async with RENDERS:
            return await asyncio.to_thread(fn, *args)
    except ocr_render.ScanError as e:
        raise _refuse(422, "pdf", str(e)) from None


@router.post("/agents/{aid}/projects/{pid}/pdf")
async def pdf(aid: int, pid: str, body: PdfPage, request: Request):
    """Страница PDF картинкой PNG, число страниц — заголовком `X-Studio-Pages`. Файл — просьба `raw`, затем
    из PDFS: память одна на пользователя и привязана к сессии — другая сессия без PIN памятью не пройдёт мимо
    `closed` моста. И из памяти страница — только после дешёвой просьбы `projects`: открыт ли компьютер этой
    сессии (заперлась и отперлась, новый канал, мост перезапущен, не на связи), решает мост, а не память."""
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    uid, now = request.state.user.id, clock.NOW()
    key = (aid, pid, path, bridge.tag(request.state.digest))
    kept = PDFS.get(uid)
    if kept is not None and kept[0] == key:
        await ask(request, aid, "projects")
        _, data, pages, _ = kept
    else:
        import office_preview

        result = await ask(request, aid, "raw", project=pid, path=path)
        suffix = "." + path.rsplit(".", 1)[-1].lower()
        if suffix in office_preview.EXTENSIONS:
            try:
                data = await office_preview.convert(await asyncio.to_thread(_raw_bytes, result), suffix)
            except office_preview.PreviewError:
                raise _refuse(422, "invalid", "Не удалось открыть предпросмотр файла") from None
            pages = await _pdfium(ocr_render.pdf_page_count, data)
        else:
            data, pages = await _pdfium(_pdf_load, result)
    if body.page > pages:
        raise _refuse(404, "page", NO_PAGE)
    png = await _pdfium(ocr_render.render_page, data, body.page - 1)
    own_agent(request, aid)
    if not _session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    if kept is None or kept[0] != key:
        PDFS[uid] = (key, data, pages, now)
    return Response(png, media_type="image/png", headers={"X-Studio-Pages": str(pages)})


@router.get("/agents/{aid}/projects/{pid}/git")
async def git(aid: int, pid: str, request: Request):
    agent = own_agent(request, aid)
    check_pid(pid)
    data = await ask(request, aid, "git", project=pid)
    link = bridge.LINKS.get(aid)
    if agent["user_id"] == request.state.user.id and link is not None and link.hello.get("git_compare") is True:
        data = {**data, "compare": True}
    return _relay(data)


@router.post("/agents/{aid}/projects/{pid}/git/compare")
async def git_compare(aid: int, pid: str, body: PathBody, request: Request):
    """Один путь в теле запроса. Версию из HEAD видит владелец компьютера."""
    agent = own_agent(request, aid)
    if agent["user_id"] != request.state.user.id:
        raise _refuse(404, "not_found", "нет такого компьютера", computer=True)
    check_pid(pid)
    path = check_path(body.path)
    if not path:
        raise _refuse(422, "path", BAD_PATH)
    require_capability(aid, "git_compare")
    result = await ask(request, aid, "git_compare", project=pid, path=path)
    texts = _strings(result, "before", "after")
    if type(result.get("exists")) is not bool or any(len(value.encode("utf-8", "surrogatepass")) > 2 * 1024 * 1024 for value in texts.values()):
        raise _refuse(502, "bridge", ODD)
    return _relay({**texts, "exists": result["exists"]})
