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
from code_transport import agent_access
from pydantic import BaseModel
import asyncio
import bridge
import clock
import code_chats
import code_files
import code_git
import code_transport
import code_visualizations
import json
import mirror_groups
import project_access
import re
import state
import studio_cli
from code_chats import (
    HISTORY_PAGE, HISTORY_TAIL, IMAGES_MAX, NEW_CHATS, NEW_CHATS_PER_MIN, TEXT_MAX, TOO_MANY,
    TURN_BODY_MAX, _turn_images,
)
from code_files import (
    FILE_BODY_MAX, FILE_MAX, RAW_MAX, SKILL_FOLDERS, SKILL_NAME, SKILL_TEXT_MAX, _image_bytes,
    check_path, project_skills,
)
from code_transport import (
    ACCESS, CHECK_SEC, IMAGE_MAX, MEMBER, ODD, PATH_MAX, PDFS, PDF_TTL_SEC, PID_RE, PING_SEC, PIN_MAX,
    RECEIPTS, RECEIPTS_MAX, RECEIPT_SEC, SSE_HEADERS, _BridgeJSON, _Watch, _event, _events,
    _expire_receipts, _first, _prior, _refuse, _relay, _session_open, _time, _turn_back, ask,
    chat_engine, check_chat, check_pid, open_without_pin, own_agent, require_capability,
    require_engine, require_engine_feature,
)
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field
from typing import Literal

router = APIRouter(prefix="/api/code", default_response_class=_BridgeJSON)


class Open(BaseModel):
    pin: str | None = Field(None, max_length=PIN_MAX)


class NewProject(BaseModel):
    root: str = Field(pattern=r"^[0-9a-f]{16}$")
    name: str = Field(min_length=1, max_length=120)


@router.post("/agents/{aid}/open", status_code=204)
async def open_agent(aid: int, body: Open, request: Request):
    agent = own_agent(request, aid, shared=True)
    if agent["user_id"] != request.state.user.id:
        await code_transport.ask(request, aid, "projects")
        return Response(status_code=204)
    try:
        await code_transport.ask(request, aid, "open", pin=body.pin)
    except HTTPException as e:
        if e.detail["code"] in ("pin", "pin_locked"):
            _event(request, agent, "pin_fail")
        raise
    _event(request, agent, "pin_ok" if body.pin is not None and agent["has_pin"] else "open")
    return Response(status_code=204)


def _code_size(data, key):
    size = data.get(key)
    return size if data.get("code_size_version") == 3 and type(size) is int and size >= 0 else None


@router.get("/agents/{aid}/projects")
async def projects(aid: int, request: Request):
    agent = own_agent(request, aid, shared=True)
    owner = agent["user_id"] == request.state.user.id
    android = agent["platform"] == "android"
    items = (await code_transport.ask(request, aid, "projects", refresh=request.query_params.get("refresh") == "true")).get("items")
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
                       **({"virtual": i.get("virtual") is True, "available": i.get("available") is not False,
                           "upload": i.get("upload") is True} if android else {}),
                       **({"dir": folder} if owner and not android and isinstance(folder := i.get("dir"), str)
                          and 0 < len(folder) <= PATH_MAX and not re.search(r"[\x00-\x1f\x7f]", folder) else {}),
                       **({"last_code_bytes": size} if (size := _code_size(i, "last_code_bytes")) is not None else {})}
                      for i in (items if isinstance(items, list) else [])
                      if isinstance(i, dict) and isinstance(i.get("pid"), str) and PID_RE.fullmatch(i["pid"])
                      and isinstance(i.get("name"), str)]}


@router.get("/agents/{aid}/project-roots")
async def project_roots(aid: int, request: Request):
    project_access.owner(request, aid)
    require_capability(aid, "project_create")
    return _relay(await code_transport.ask(request, aid, "project_roots"))


@router.post("/agents/{aid}/projects", status_code=201)
async def project_create(aid: int, body: NewProject, request: Request):
    project_access.owner(request, aid)
    require_capability(aid, "project_create")
    return _BridgeJSON(await code_transport.ask(request, aid, "project_create", root=body.root, name=body.name), status_code=201)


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
    data = await code_transport.ask(request, aid, "project_summary", project=pid, code_size=code_size,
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
        listing = await code_transport.ask(request, aid, "chats", project=pid, refresh=request.query_params.get("refresh") == "true")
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
    return _relay(await code_transport.ask(request, aid, "mcp_get", project=pid, engine=engine))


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
    return _relay(await code_transport.ask(request, aid, "mcp_save", project=pid, engine=engine, config=body.config))


@router.get("/agents/{aid}/info")
async def computer_info(aid: int, request: Request):
    from computer_info import clean

    own_agent(request, aid)
    require_capability(aid, "computer_info")
    data = await code_transport.ask(request, aid, "computer_info")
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
    data = await code_transport.ask(request, aid, 'terminal_info')
    try:
        links = clean(data)
    except ValueError:
        raise _refuse(502, 'invalid', 'Проверьте адреса терминала в локальном меню моста') from None
    return _BridgeJSON(links, headers={'Cache-Control': 'no-store'})


async def _phone(request, aid, op, **args):
    if project_access.owner(request, aid)["platform"] != "android":
        raise _refuse(409, "unsupported", "Требуется телефон с Android")
    data = await code_transport.ask(request, aid, op, **args)
    waiting = op == "android_app_action" and data.get("waiting") is True
    return _BridgeJSON(data, status_code=202 if waiting else 200, headers={"Cache-Control": "no-store"})


@router.get("/agents/{aid}/android/status")
async def phone_status(aid: int, request: Request):
    return await _phone(request, aid, "android_status", passive=True)


@router.get("/agents/{aid}/android/apps")
async def phone_apps(aid: int, request: Request, cursor: int = 0, limit: int = 50):
    if not 0 <= cursor <= 100000 or not 1 <= limit <= 100:
        raise _refuse(422, "invalid", "Проверьте границы страницы")
    return await _phone(request, aid, "android_apps", cursor=cursor, limit=limit)


class PhoneAction(BaseModel, extra="forbid"):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    package: str = Field(max_length=255, pattern=r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")
    action: Literal["launch", "settings"]


@router.post("/agents/{aid}/android/apps/action")
async def phone_action(aid: int, request: Request, body: PhoneAction):
    return await _phone(request, aid, "android_app_action", **body.model_dump())


@router.get("/agents/{aid}/android/actions/{action_id}")
async def phone_outcome(aid: int, request: Request, action_id: str):
    if not re.fullmatch("[0-9a-f]{32}", action_id):
        raise _refuse(422, "invalid", "Неверный номер действия")
    return await _phone(request, aid, "android_action_status", request_id=action_id, passive=True)


class PhoneTurn(BaseModel, extra="forbid"):
    turn: str = Field(pattern=r"^[0-9a-f]{32}$")


@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/pause")
@router.post("/agents/{aid}/projects/{pid}/chats/{chat}/resume")
async def phone_pause(aid: int, pid: str, chat: str, request: Request, body: PhoneTurn):
    op = "android_pause" if request.url.path.endswith("/pause") else "android_resume"
    return await _phone(request, aid, op, project=check_pid(pid), chat=check_chat(chat), turn=body.turn)


@router.post("/agents/{aid}/studio-cli/install")
async def install_studio_cli(aid: int, request: Request):
    if project_access.owner(request, aid)["platform"] == "android":
        raise _refuse(409, "unsupported", "На Android Studio CLI встроен в мост")
    studio_cli.require(request.state.user.id)
    if (link := bridge.LINKS.get(aid)) and "studio_install" not in link.hello:
        raise _refuse(409, "unsupported", "Обновите мост для установки Studio CLI")
    data = await code_transport.ask(request, aid, "studio_install", studio_allowed=True)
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
    return _BridgeJSON(software(await code_transport.ask(request, aid, 'software_versions', refresh=refresh, passive=not refresh),
                                inventory=inventory),
                       headers={'Cache-Control': 'no-store'})


@router.get('/agents/{aid}/self-check')
async def self_check(aid: int, request: Request):
    """Самопроверка моста — только владельцу после PIN; ответ не сохраняется и в журнал не пишется."""
    from computer_info import self_check as clean

    own_agent(request, aid)
    require_capability(aid, 'self_check')
    return _BridgeJSON(clean(await code_transport.ask(request, aid, 'self_check')), headers={'Cache-Control': 'no-store'})


@router.get('/agents/{aid}/log')
async def agent_log(aid: int, request: Request):
    """Последние строки `agent.log` — ретрансляция владельцу после PIN, без записи в базу и журнал."""
    from computer_info import log_lines

    own_agent(request, aid)
    require_capability(aid, 'agent_log')
    return _BridgeJSON(log_lines(await code_transport.ask(request, aid, 'agent_log')), headers={'Cache-Control': 'no-store'})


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
    return _BridgeJSON(software(await code_transport.ask(request, aid, 'software_update', software=tool, **selector), inventory=inventory),
                       headers={'Cache-Control': 'no-store'})


@router.post('/agents/{aid}/software/cancel')
async def software_update_cancel(aid: int, request: Request, inventory: bool = False):
    from computer_info import software

    own_agent(request, aid)
    require_capability(aid, 'software_versions')
    return _BridgeJSON(software(await code_transport.ask(request, aid, 'software_update_cancel'), inventory=inventory),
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
    return await code_transport.ask(request, aid, "agent_update", **release)


@router.get("/agents/{aid}/update")
async def agent_update_status(aid: int, request: Request):
    own_agent(request, aid)
    require_capability(aid, "agent_update")
    return _update_status(await code_transport.ask(request, aid, "agent_update_status"))


@router.delete("/agents/{aid}/update")
async def cancel_agent_update(aid: int, request: Request):
    """«Отменить обновление»: права — как у запуска (владелец, открытый PIN компьютера, CSRF)."""
    own_agent(request, aid)
    require_capability(aid, "agent_update")
    require_capability(aid, "agent_update_cancel")
    return _update_status(await code_transport.ask(request, aid, "agent_update_cancel"))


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


router.get("/agents/{aid}/access", status_code=204)(agent_access)
router.include_router(code_git.router)
router.include_router(code_files.router)
router.include_router(code_chats.router)
