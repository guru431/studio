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
import bridge
import clock
import code_chats
import code_files
import code_git
import code_transport
import code_visualizations
import mirror_groups
import project_access
import state
from studio_native import core, execute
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
    ACCESS, CHECK_SEC, IMAGE_MAX, MEMBER, ODD, PATH_MAX, PDFS, PDF_TTL_SEC, PING_SEC, PIN_MAX, REMOTE,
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
    await execute(core.workspace_open_device(request, aid, body.pin))
    return Response(status_code=204)


@router.get("/agents/{aid}/projects")
async def projects(aid: int, request: Request):
    return await execute(core.workspace_list_projects(request, aid))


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


@router.get("/agents/{aid}/projects/{pid}/summary")
async def project_summary(aid: int, pid: str, request: Request):
    return await execute(core.workspace_project_summary(request, aid, pid))


class McpSettings(BaseModel):
    config: dict


@router.get("/agents/{aid}/projects/{pid}/mcp")
async def mcp_settings(aid: int, pid: str, request: Request,
                       engine: Literal["claude", "codex", "opencode", "deepseek", "antigravity", "pi"] = "claude"):
    return _relay(await execute(core.workspace_project_mcp(request, aid, pid, engine, None)))


@router.put("/agents/{aid}/projects/{pid}/mcp")
async def save_mcp_settings(aid: int, pid: str, body: McpSettings, request: Request,
                            engine: Literal["claude", "codex", "opencode", "deepseek", "antigravity", "pi"] = "claude"):
    return _relay(await execute(core.workspace_project_mcp(request, aid, pid, engine, body.config)))


@router.get("/agents/{aid}/info")
async def computer_info(aid: int, request: Request):
    data = await execute(core.workspace_machine_report(request, aid, "computer_info"))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


@router.get('/agents/{aid}/terminal')
async def terminal_info(aid: int, request: Request):
    data = await execute(core.workspace_terminal_request(request, aid, None))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


class TerminalFrame(BaseModel, extra="forbid", strict=True):
    action: Literal["start", "io", "stop"]
    control: str = Field(pattern=r"^[0-9a-f]{32}$")
    seq: int = Field(ge=0, le=2**31 - 1)
    cols: int = Field(ge=20, le=400)
    rows: int = Field(ge=4, le=150)
    data: str = Field(default="", max_length=4096, pattern=r"^[A-Za-z0-9+/]*={0,2}$")


@router.post("/agents/{aid}/terminal")
async def terminal_exchange(aid: int, body: TerminalFrame, request: Request):
    data = await execute(core.workspace_terminal_request(request, aid, body))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


async def _phone(request, aid, op, **args):
    REMOTE.phone(request, aid, op, args, (project_access.owner, require_capability))
    data = await code_transport.ask(request, aid, op, **args)
    return _BridgeJSON(data, status_code=REMOTE.phone_status(op, data), headers={"Cache-Control": "no-store"})


@router.get("/agents/{aid}/android/status")
async def phone_status(aid: int, request: Request):
    return await _phone(request, aid, "android_status", passive=True)


@router.get("/agents/{aid}/android/apps")
async def phone_apps(aid: int, request: Request, cursor: int = 0, limit: int = 50):
    return await _phone(request, aid, "android_apps", cursor=cursor, limit=limit)


class PhoneAction(BaseModel, extra="forbid"):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    package: str = Field(max_length=255, pattern=r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")
    action: Literal["launch", "settings"]


@router.post("/agents/{aid}/android/apps/action")
async def phone_action(aid: int, request: Request, body: PhoneAction):
    return await _phone(request, aid, "android_app_action", **body.model_dump())


class PhoneProjectAction(BaseModel, extra="forbid"):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    action: Literal["create", "remove"]
    project: str | None = Field(default=None, pattern=r"^[0-9a-f]{16}$")


@router.post("/agents/{aid}/android/projects/action")
async def phone_project_action(aid: int, request: Request, body: PhoneProjectAction):
    return await _phone(request, aid, "android_project_action", **body.model_dump(exclude_none=True))


@router.get("/agents/{aid}/android/actions/{action_id}")
async def phone_outcome(aid: int, request: Request, action_id: str):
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
    return await execute(core.workspace_install_cli(request, aid))


@router.get('/agents/{aid}/software')
async def software_versions(aid: int, request: Request, refresh: bool = False, inventory: bool = False):
    data = await execute(core.workspace_software(request, aid, refresh, inventory, None))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


@router.get('/agents/{aid}/self-check')
async def self_check(aid: int, request: Request):
    """Самопроверка моста — только владельцу после PIN; ответ не сохраняется и в журнал не пишется."""
    data = await execute(core.workspace_machine_report(request, aid, "self_check"))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


@router.get('/agents/{aid}/log')
async def agent_log(aid: int, request: Request):
    """Последние строки `agent.log` — ретрансляция владельцу после PIN, без записи в базу и журнал."""
    data = await execute(core.workspace_machine_report(request, aid, "agent_log"))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


@router.post('/agents/{aid}/software/{tool}/update')
async def software_update(aid: int, tool: str, request: Request, installation: str | None = None, inventory: bool = False):
    data = await execute(core.workspace_software(request, aid, None, inventory, (tool, installation)))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


@router.post('/agents/{aid}/software/cancel')
async def software_update_cancel(aid: int, request: Request, inventory: bool = False):
    data = await execute(core.workspace_software(request, aid, None, inventory, None))
    return _BridgeJSON(data, headers={"Cache-Control": "no-store"})


@router.post("/agents/{aid}/update")
async def update_agent(aid: int, request: Request):
    return await execute(core.workspace_update_bridge(request, aid, "agent_update"))


@router.get("/agents/{aid}/update")
async def agent_update_status(aid: int, request: Request):
    return await execute(core.workspace_update_bridge(request, aid, "agent_update_status"))


@router.delete("/agents/{aid}/update")
async def cancel_agent_update(aid: int, request: Request):
    """«Отменить обновление»: права — как у запуска (владелец, открытый PIN компьютера, CSRF)."""
    return await execute(core.workspace_update_bridge(request, aid, "agent_update_cancel"))


router.get("/agents/{aid}/access", status_code=204)(agent_access)
router.include_router(code_git.router)
router.include_router(code_files.router)
router.include_router(code_chats.router)
