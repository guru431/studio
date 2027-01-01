"""Компьютеры с мостом Claude Code: привязка и учёт (спека 2026-10-28-studio-claude-code-design, 6.1, 6.2, 6.4;
протокол docs/superpowers/specs/2026-10-28-studio-code-bridge-protocol.md, §1).

- Привязка — `POST /api/agent/enroll {login, password, name[, code]}` без сессии (`auth.OPEN_API`): учётка студии —
  право подключать компьютеры, поэтому логин и пароль проверяет `auth.check_password` — тем же путём, с теми
  же паузами и общим счётом неудач, что и `/login`; второй фактор — код приложения-аутентификатора (`totp.verify`) или,
  без него, код из письма — в поле `code`. Ключ устройства — случайный, в ответе один раз, в базе —
  только `security.digest` (как сессия). Смена пароля его не гасит; отзыв — `DELETE /api/agents/<id>` из
  студии или `DELETE /api/agent/enroll` самим мостом (ключ — заголовком `Authorization`; «Отключиться» в окне
  моста); канал на связи закрывается 4401 (`bridge.drop`). «На связи», модели и усилия — из канала (`bridge.LINKS`).
- Перенос на новый компьютер — `POST /api/agents/<id>/replace {new_id, password}` (`replace`): новая привязка
  наследует id, имя, доступы, зеркала и вкладки прежней, прежний ключ отозван.
- Установщик моста — `GET /api/agent/download` (только вошедшим): `AGENT_SETUP` рядом с кодом кладёт выкладка
  (`deploy/deploy.sh` собирает EXE и ZIP из одного HEAD); секретов в них нет.
  Для терминала Linux вошедшая сессия выдаёт короткоживущий пропуск только на этот установщик.
  `GET /api/agent/package` — ZIP самому мосту по действующему ключу устройства активной учётки.
- Компьютеры и история подключений — только свои: чужой id — 404. История только добавляется (`bridge.record`)
  и только читается: ни DELETE, ни «Удалить всю историю».
- Журнал — id и коды: ни ключа, ни логина и пароля, ни имени компьютера.
"""
import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from cryptography.fernet import InvalidToken
from pydantic import BaseModel, Field

import auth
import agent_release
import bridge
import clock
import email_accounts
import lock_policy
import security
import project_access
import security_log
import state
import studio_cli
import totp
from http_json import JSONResponse
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter()

NAME_MAX = 64
EVENTS_PAGE = 50
#: видов в фильтре `kinds` истории подключений — не больше
EVENT_KINDS_MAX = 20
#: архив моста — `<корень кода>/agent/studio-agent.zip`, рядом с `app/` (кладёт выкладка; тесты подменяют)
AGENT_ZIP = Path(__file__).resolve().parent.parent / "agent" / "studio-agent.zip"
AGENT_SETUP = AGENT_ZIP.with_name("studio-agent-setup.exe")
AGENT_MACOS = AGENT_ZIP.with_name("studio-agent-setup.pkg")
AGENT_LINUX = AGENT_ZIP.with_name("studio-agent-setup.sh")
AGENT_ANTIGRAVITY = AGENT_ZIP.with_name("studio-agent-agy.exe")
INSTALL_TTL = 10 * 60
LINUX_INSTALL_PATH = "/api/agent/linux-installer"
FOREIGN = "запрос пришёл с чужого сайта"


def _refuse(ip: str, status: int, code: str, message: str, what: str = "привязка") -> HTTPException:
    log.warning("%s с %s: %s", what, ip, code)
    return HTTPException(status, {"code": code, "message": message})


_devices = core.WorkspaceDevices(HTTPException, _refuse, log, FOREIGN)


_device = core.installer_device


@router.get("/api/agent/rotate")
async def enrolled_device(request: Request):
    return JSONResponse(_devices.verified(request, auth, _device), headers={"Cache-Control": "no-store"})


@router.post("/api/agent/enroll")
@router.post("/api/agent/rotate")
async def enroll(request: Request):
    result, status = await execute(core.bridge_enroll_request(request))
    return JSONResponse(result, status_code=status, headers={"Cache-Control": "no-store"})


@router.delete("/api/agent/enroll")
async def unenroll(request: Request):
    """Отвязка самим мостом («Отключиться»): ключ устройства — заголовком, как у канала; учётка может быть и
    отключённой — забыть компьютер мост вправе. Дальше — как отзыв из студии: строка прочь, событие `revoke`
    (устройство — «мост»), канал на связи — 4401."""
    await execute(core.installer_remove_device(request, None))
    return Response(status_code=204)


@router.get("/api/agent/download")
async def download(request: Request):
    """Установщик выбранной платформы доступен только вошедшим."""
    return await execute(core.installer_package_request(request, False))


@router.get("/api/agent/android-release")
async def android_release():
    return {"android_release": await asyncio.to_thread(agent_release.android)}


async def _apk():
    return await execute(core.installer_android_file())


_installer_file = core.installer_response


@router.post("/api/agents/linux-install")
async def linux_install_command(request: Request):
    return core.installer_linux_command(request)


@router.get(LINUX_INSTALL_PATH)
async def linux_install_download(request: Request):
    """Пропуск привязан к выдавшей сессии. В заголовке запроса нет cookie или ключа устройства."""
    return core.installer_linux_file(request)


@router.get("/api/agents")
async def list_agents(request: Request, refresh: bool = False):
    return await execute(core.workspace_catalogue(request, refresh))


async def _refresh_catalog(request: Request, link: bridge.Link, engine: str) -> None:
    """Обновление страницы: не открывает PIN, не продлевает его срок и не заменяет канал."""
    await execute(core.workspace_refresh_engine(request, link, engine))


@router.get("/api/agent/package")
async def update_package(request: Request):
    """Загрузка самим мостом: только действующий ключ устройства активной учётки."""
    return await execute(core.installer_package_request(request, True))


@router.get("/api/agents/events")
async def list_events(request: Request, before: int | None = None, kinds: str | None = None):
    """`kinds` — виды через запятую («Важное» страницы — всё, кроме `online`/`offline`): страницы фильтра идут
    по тем же `next`, что и полная история."""
    return _devices.history(state.DB, request.state.user.id, before, kinds, EVENT_KINDS_MAX, EVENTS_PAGE)


@router.delete("/api/agents/{aid}")
async def revoke(request: Request, aid: int):
    await execute(core.installer_remove_device(request, aid))
    return Response(status_code=204)


class Replace(BaseModel):
    new_id: int
    password: str = Field(max_length=1024)


@router.get("/api/agents/{aid}/replace")
async def replace_losses(request: Request, aid: int, new_id: int):
    """Что уйдёт каскадом со строкой нового компьютера при `replace` — для окна подтверждения: действующие выдачи
    участникам, его копии в группах зеркал и действующие ссылки «Поделиться» на его чаты."""
    return _devices.before_replace(state.DB, request.state.user.id, aid, new_id, clock.NOW)


@router.post("/api/agents/{aid}/replace")
async def replace(request: Request, aid: int, body: Replace):
    """«Заменить компьютер»: ключ своего нового компьютера `new_id` (уже привязанного) переходит к прежнему `aid`.
    У `aid` остаются id, имя, выдачи участников (с ролью и сроком), зеркала, вкладки и отметки чатов — всё, что
    ссылается на id (у копий зеркал — без «после хода» и прежних состояний пар); прежний ключ отозван (канал
    прежнего моста — 4401). Строка нового уходит вместе со своими вкладками, отметками, выдачами, копиями зеркал и
    ссылками (окно называет их числами — `replace_losses`), место учётки на нём переходит к `aid`; канал нового —
    1012: мост переподключится тем же ключом и придёт как `aid` (имя — из `welcome`). Пароль —
    `auth.confirm_password`. Шага схемы нет."""
    return await execute(core.bridge_replace_device(request, aid, body))
