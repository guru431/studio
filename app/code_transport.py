"""Канал просьб, квитанции повторной отправки и потоки событий подключённого моста."""
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
import asyncio
import auth
import bridge
import clock
import code_visualizations
import json
import lock_policy
import logging
import math
import project_access
import re
import sqlite3
import state
import studio_cli
import uuid
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import Field
from typing import Any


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

PID_RE = re.compile(r"[0-9a-f]{16}")
STATUS = {"closed": 409, "pin": 403, "pin_locked": 403, "pin_needed": 409, "not_found": 404, "outside": 403,
          "stale_frame": 409, "permission_revoked": 403, "phone_locked": 409,
          "too_large": 413, "binary": 415, "conflict": 409, "busy": 409, "running": 409, "idle": 409, "gone": 410,
          "not_git": 409, "git_unavailable": 409, "invalid": 422, "read_only": 409, "unsupported": 409, "owned": 409, "exists": 409,
          "desktop_disabled": 409, "desktop_unavailable": 409, "writer_active": 409, "file_access": 403, "error": 502}
PIN_MAX = 64

IMAGE_MAX = 10 * 1024 * 1024

PATH_MAX = 1024

PING_SEC = 15
CHECK_SEC = 1                    # поток сверяет свою сессию на событиях не чаще
PDF_TTL_SEC = 300

PDF_RENDERS = 2                  # страниц PDF раздела в потоках сразу: остальные ждут на цикле, а не в пуле

MEMBER = "участник"              # устройство строки истории владельца о новом чате участника

SEARCH_WAIT = 20                 # с ожидания ответа `chat_search_all`: мост ищет до 16 с (`discovery.SEARCH_SECONDS` + 1)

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


class DiscoveryQuery(BaseModel):
    query: str = Field(max_length=200, pattern=r"^[^\x00-\x1f]*$")


class _Receipt:
    """Просьба `turn`/`steer` с `request_id`: задача `ask` (её не обрывает обрыв запроса) и время."""

    def __init__(self, op: str, task: asyncio.Future):
        self.op, self.task, self.at = op, task, clock.NOW()


#: (учётка, компьютер, проект, чат, движок, request_id) → _Receipt — память процесса: повтор отправки после обрыва связи
#: не просит мост второй раз. Принятая живёт RECEIPT_SEC; отказ квитанцию снимает — повтор разрешён.
RECEIPTS: dict[tuple[int, int, str, str, str, str], _Receipt] = {}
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
            studio_cli.require(request.state.user.id, agent["user_id"])
            if op in ("state", "turn"):
                studio_cli.configure(request.state.user.id, aid, op, args, android=link.hello.get("android_v1", False))
        catalog_read = op in ("chats", "activity", "chat_search", "chat_search_all")
        if catalog_read and link.hello.get("studio") and studio_cli.available(request.state.user.id, agent["user_id"]):
            args["include_studio"] = True
        metadata_read = op in ("state", "subagents")
        if metadata_read and link.metadata_reads >= 4:
            raise _refuse(429, "busy", "Дождитесь завершения чтения настроек")
        if metadata_read:
            link.metadata_reads += 1
        try:
            data = await bridge.call(aid, op, bridge.tag(request.state.digest),
                                     **({"timeout": reply_timeout} if reply_timeout is not None else {}), **args)
            if "studio_turn" in args and link.hello.get("android_v1") and data.get("turn") != args["studio_turn"]:
                raise _refuse(409, "conflict", "Проверьте принятый ход в истории телефона")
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
            if agent["platform"] == "android":
                project_access.owner(request, aid)
                if bridge.LINKS.get(aid) is not link:
                    raise _refuse(409, "offline", "Телефон переподключился")
            if scope is not None:
                project_access.agent(request.state.user.id, aid, pid, shared=pid is None)
            if args.get("engine") == "studio":
                studio_cli.require(request.state.user.id, agent["user_id"])
        except HTTPException as error:
            error.accepted = data          # мост просьбу уже принял: отказ — только про ответ запросу (`_accepted`)
            raise
        if (catalog_read and isinstance(data.get("items"), list)
                and not studio_cli.available(request.state.user.id, agent["user_id"])):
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
    if agent["platform"] == "android" and (selected != "studio" or chat is not None and row is None):
        raise _refuse(409, "unsupported", "На телефоне нужен чат Studio CLI")
    if selected == "studio":
        studio_cli.require(request.state.user.id, agent["user_id"])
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


def require_capability(aid: int, capability: str):
    link = bridge.LINKS.get(aid)
    if link is not None and link.hello.get(capability) is not True:
        raise _refuse(409, "unsupported", "Обновите мост на компьютере для этой возможности")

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


def _stream_open(digest: str, access: tuple[int, str] | None, *, studio=False) -> bool:
    if not _session_open(digest):
        return False
    if access is None and not studio:
        return True
    uid = state.DB.execute("SELECT user_id FROM sessions WHERE digest = ?", (digest,)).fetchone()[0]
    try:
        owner = project_access.agent(uid, *access)["user_id"] if access is not None else uid
        return not studio or studio_cli.available(uid, owner)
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
    if (studio or access is not None or first and first[0] == "unsent") and not _stream_open(digest, access, studio=studio):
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
        if studio or access is not None or kind == "ping" or (kind == "ev" and now - checked >= CHECK_SEC):
            checked = now
            if not _stream_open(digest, access, studio=studio):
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


async def _idle(unsent, digest, access, studio=False):
    if (studio or unsent) and not _stream_open(digest, access, studio=studio):
        yield _sse("closed", {})
        return
    if unsent:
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

BAD_BODY = "неверный запрос"

#: последний открытый PDF пользователя: (ключ (aid, pid, path, сессия), байты, страниц, время) — листание
#: не тянет файл с машины на каждую страницу; срок — PDF_TTL_SEC от загрузки (чистит каждый маршрут раздела,
#: `own_agent`), сессия заперлась или отперлась — сразу (`bridge.forget` → `_forget_pdf`)
PDFS: dict[int, tuple[tuple, bytes, int, float]] = {}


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
