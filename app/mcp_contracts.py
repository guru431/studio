"""Контракты Studio для любых MCP-серверов (docs/architecture/mcp-contracts.md).

Сервер объявляет их в `initialize` — `capabilities.experimental`, значение каждого ключа — объект с `version`:
`studio/files` («Мои файлы»), `studio/user-files` (файлы пользователя для инструментов сервера, список — в `files`)
и `studio/status` (состояние источника). Маршруты контрактов — HTTP на хосте сервера (`mcp_sections.endpoint`) с
теми же заголовками, что у JSON-RPC: ключ сервера и `X-Studio-User` общего сервера. Доступ к серверу — как у
остального MCP (`mcp_client.row`: группы доступа, своё и общее).

Содержимое файлов пользователя Studio не хранит, модели не передаёт и в журнал не пишет: в журнал — только id
сервера и размер.
"""

import asyncio
from dataclasses import dataclass, field
import logging
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request

import access
import clock
import forms
import mcp_client as mcp
import mcp_sections
import mcp_sources
import upstream
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/mcp")

STATUS_TTL_SEC = 15                          # срок состояния сервера для одной учётки
STATUS_SEC = 5                               # срок ответа `/status`
STATUS_KEEP = 512                            # записей кэша состояния; лишние — старейшие
USER_FILE_MAX = 1024 * 1024                  # потолок файла пользователя поверх `max_bytes` контракта
USER_FILES_MAX = 16                          # файлов пользователя у одного сервера
REPLY_MAX = 64 * 1024                        # JSON-ответ маршрута контракта
TITLE_MAX = 120
ACCEPT_MAX = 200
MESSAGE_MAX = 200
QUEUE_MAX = 10**6
STATES = ("ok", "busy", "down")
STATUS_FAILED = "Состояние сервера не получено"

STATUS: dict[tuple, tuple[float, dict]] = {}


@dataclass(frozen=True)
class Features:
    files: dict | None                       # `studio/files`: {max_upload, chunk} или None
    user_files: list = field(default_factory=list)   # `studio/user-files`: [{key, title, accept, max_bytes}]
    status: bool = False                     # `studio/status`
    jobs: bool = False                       # `studio/jobs`


def features(catalog: mcp_sources.Catalog) -> Features:
    """Контракты сервера из `capabilities.experimental` каталога. Неизвестная версия, неверное значение или
    неверная запись — как не объявленные; предел файла пользователя — не больше USER_FILE_MAX."""
    limits = USER_FILE_MAX, USER_FILES_MAX, TITLE_MAX, ACCEPT_MAX
    return Features(*core.mcp_features(catalog.capabilities, limits))


async def server_features(session) -> Features:
    """Контракты сервера сессии по каталогу (кэш `mcp_sources`)."""
    try:
        return features(await mcp_sources.catalog(session, mcp_sources.LIST_SEC))
    except TimeoutError:
        raise mcp.refused("MCP не ответил вовремя") from None


async def call(session, method, path, *, content=None, timeout=mcp.TIMEOUT, headers=None,
               content_type="application/octet-stream", reply_max=REPLY_MAX):
    """Маршрут контракта на сервере: (код HTTP, разобранный JSON или None). Тело ответа — не больше `reply_max`;
    `headers` — заголовки маршрута поверх заголовков сервера (my_files: `X-Studio-Path`, `Content-Range`)."""
    return await execute(core.mcp_contract_call(session, method, path, content, timeout,
                                                (headers, content_type), reply_max))


async def _exchange(session, method, path, headers, content, timeout, reply_max):
    async with asyncio.timeout(timeout):
        async with upstream.stream(SimpleNamespace(id=session.sid), method, mcp_sections.endpoint(session, path),
                                   keyless=True, headers=headers, content=content, timeout=timeout) as response:
            data = await execute(core.read_limited(response.aiter_bytes(), reply_max))
            return response.status_code, data


def _failed(code, body):
    """Отказ сервера контракта — тем же кодом для 404 и 413, остальное — 409; слова сервера, если он их дал."""
    return mcp.refused(*core.mcp_contract_failure(code, body, MESSAGE_MAX))


def _session(request, sid):
    uid = request.state.user.id
    return mcp.Session(mcp.row(uid, sid), uid=uid)


# ---- файлы пользователя (`studio/user-files`) -----------------------------------------------------------

@router.get("/{sid}/user-files")
async def user_files(sid: int, request: Request):
    """Файлы пользователя, объявленные сервером, и есть ли они в его личной папке; без контракта — пусто."""
    return await execute(core.mcp_contract_files(_session(request, sid), None, None))


@router.put("/{sid}/user-files/{key}")
async def put_user_file(sid: int, key: str, request: Request):
    """Тело запроса — файл на место файла пользователя `key`: не больше `max_bytes` контракта (и USER_FILE_MAX)."""
    return await execute(core.mcp_contract_files(_session(request, sid), key, request))


@router.delete("/{sid}/user-files/{key}")
async def delete_user_file(sid: int, key: str, request: Request):
    return await execute(core.mcp_contract_files(_session(request, sid), key, None))


# ---- состояние источника (`studio/status`) --------------------------------------------------------------

def _user(session):
    """Чьё состояние: общий сервер различает учётки по `X-Studio-User`, личный принадлежит своей учётке."""
    return core.mcp_user_scope(session, access.studio_user)


async def _status_of(item, uid):
    return await execute(core.mcp_contract_status(mcp.Session(item, uid=uid), item["id"]))


@router.get("/status")
async def status(request: Request):
    """{"<sid>": {state, queue, message}} включённых серверов учётки, объявивших `studio/status`."""
    uid = request.state.user.id
    items = mcp.servers(uid, enabled_only=True)
    found = await asyncio.gather(*(_status_of(item, uid) for item in items))
    return core.mcp_status_list(items, found)


JOB_STATES = {"queued", "running", "completed", "failed", "cancelled", "interrupted", "expired", "waiting_gpu", "unknown"}


@router.get("/servers/{sid}/jobs")
async def jobs(sid: int, request: Request, cursor: str = ""):
    return await execute(core.mcp_contract_jobs(request, sid, cursor, False))


@router.get("/servers/{sid}/jobs/{jid}/result")
async def job_result(sid: int, jid: str, request: Request):
    return await execute(core.mcp_contract_jobs(request, sid, jid, True))
