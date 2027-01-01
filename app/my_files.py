"""«Мои файлы» на серверах MCP с контрактом `studio/files` (docs/architecture/mcp-contracts.md) и личная ссылка на
файл на сутки.

Маршруты `/api/my-files` — прокси на HTTP-маршруты контракта (`mcp_sections.endpoint`) с заголовками сервера и
`X-Studio-User` учётки (`mcp_client.Session.headers`): общий сервер различает учётки по нему, поэтому каждый видит
только свою папку, администратор — тоже свою. Доступ к серверу — как у остального MCP (`mcp_client.row`: своё,
общее, группы доступа). Скачивание и ZIP — по ticket (шифр `STUDIO_DATA_KEY`: учётка, сервер, подпись его адреса и
ключа, срок TICKET_SEC), потоком с Range; загрузка — кусками не больше CHUNK.

Ссылка (`file_links`): токен `secrets.token_urlsafe(32)` только во фрагменте адреса `/f#<token>`, в базе — sha256,
путь и имя — шифром, срок LINK_SEC. Анонимный вход `/f` со своей защитой: тело POST ≤ `chat_shares.PUBLIC_BODY_MAX`
(`chat_shares.public_guard`), чужой `Origin` — 403, все отказы — одинаковый 404 без имени файла, неудачи —
`email_accounts.throttle` по адресу (FAILS за FAIL_SEC, потом 429 `file_locked`). `POST /f/open` выдаёт cookie
`studio_file` (OPEN_SEC, только `/f/file`) с зашифрованными id ссылки и временем выдачи. Каждый вход сверяет
метаданные и доступ. Выдача берёт байты из временного файла, проверенного по SHA-256, и повторно использует
его для Range в течение действия cookie.
Файлы защищённого источника (`mcp_servers.protected`) ссылкой не выдаются: создание — 409 `protected`, прежняя ссылка
сервера, ставшего защищённым, — тот же 404 на каждом входе (`_resolve`). В журнал — только id и числа: путей, имён и
токенов там нет.
"""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import logging
import re
from types import SimpleNamespace
from typing import Literal
from urllib.parse import unquote

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import auth
import chat_shares
import clock
import documents
import email_accounts
import images
import mcp_client as mcp
import mcp_contracts
import mcp_sections
import mcp_sources
import media
import lock_policy
import office_preview
import ocr_render
import protected_policy
import security
import state
from http_json import JSONResponse
from studio_native import core, execute, stream, within

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/my-files")
public = APIRouter()

LINK_SEC = 86400                              # срок личной ссылки на файл
CHUNK = 32 * 1024 * 1024                      # кусок загрузки (Apache: на 1 МиБ больше)
OPEN_SEC = 600                                # cookie `studio_file` после `POST /f/open`
TICKET_SEC = 3 * 3600                         # ticket скачивания и ZIP: докачка браузером
TICKET_MAX = 8192
PATH_MAX = 1024
NAME_MAX = 255
LIST_MAX = 4 * 1024 * 1024                    # JSON списка папки
ENTRIES_MAX = 10_000
LINKS_MAX = 100                               # действующих ссылок учётки
LINK_DISK_RESERVE = 256 << 20
LINK_METADATA_SEC = 8
LINK_DOWNLOAD_SEC = 300
LINK_HASH_CHUNK = 1 << 20
LINK_OPENS_MAX = 8
LINK_CACHE_MAX = 4
LINK_CACHE_BYTES = 2 << 30
LINK_OPEN_IDS: set[str] = set()
LINK_OPEN_IPS: set[str] = set()
LINK_SNAPSHOTS = {}
STORAGE_SEC = 5                               # опрос объёма для «Хранилища»
ZIP_SEC = mcp.TIMEOUT * 10                    # «ZIP папки» ждёт сборки архива сервером (Apache: свой ProxyPass)
FAILS = 30                                    # неудач `/f` с адреса за FAIL_SEC
FAIL_SEC = 900
COOKIE = "studio_file"
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")
ID_RE = re.compile(r"[0-9a-f]{32}")
GONE = "Ссылка недоступна"
UNAVAILABLE = "Файл недоступен"
PROTECTED = "Сервер MCP — защищённый источник: ссылкой на его файл поделиться нельзя"

class PathIn(BaseModel):
    path: str = Field(default="", max_length=PATH_MAX)


class CopyIn(PathIn):
    destination: str = Field(default="", max_length=PATH_MAX)
    artifact_id: str | None = Field(default=None, pattern=r"^art_[a-f0-9]{32}$")


class ZipIn(PathIn):
    exclude: list[str] = Field(default_factory=list, max_length=ENTRIES_MAX)


class TicketIn(PathIn):
    preview: bool = False


class IdIn(BaseModel):
    id: str = Field(pattern=ID_RE.pattern, max_length=32)


class TokenIn(BaseModel):
    token: str = Field(max_length=128)
    password: str = Field(default="", max_length=128)
    item: str = Field(default="", max_length=64)


def _not_found(message=UNAVAILABLE):
    return mcp.refused(message, "not_found", 404)


_path = core.personal_storage_path
_b64 = core.personal_encoded_path


async def _features(item, uid):
    """(Session, контракт `studio/files`) включённого сервера учётки; без контракта — 404."""
    return await execute(core.personal_features(item, uid))


@asynccontextmanager
def _server(request, sid):
    return stream(core.personal_session_scope(request, sid))


async def _post(session, route, body, reply_max=mcp_contracts.REPLY_MAX, timeout=mcp.TIMEOUT):
    return await execute(core.personal_post(session, route, body, reply_max, timeout))


file_timestamp = core.file_timestamp


async def _entry(session, path, *, timeout=mcp.TIMEOUT):
    """Запись файла `path` из списка его папки (имя, размер); нет или папка — 404."""
    return await execute(core.personal_stat(session, path, timeout))


# ---- ticket скачивания ---------------------------------------------------------------------------------------

PREVIEW_MAX = 16 << 20
PREVIEW_MEDIA, PREVIEW_TEXT = core.personal_preview_types(media.EXT, documents.SUFFIXES)
OFFICE_CACHE = {}
WEB_PREVIEW_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
                   "font-src data:; media-src data:; frame-src 'none'; object-src 'none'; base-uri 'none'; "
                   "form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts")


preview_kind = core.personal_preview_kind


def _ticket(session, kind, value):
    return core.personal_issue_ticket(session, kind, value, mcp_sources.stamp, clock.NOW, security.encrypt)


_redeem = core.personal_redeem_session


async def _stream(session, route, extra, request, name, missing, *, inline=None):
    """Файл сервера потоком через Studio: Range, всегда вложением (`application/octet-stream`, `nosniff`,
    песочница CSP). Сервер ответил 404 — `missing()`."""
    return await within(AsyncExitStack(), core.personal_fetch, session, route, extra, request,
                        (name, missing, inline))


# ---- «Мои файлы» ---------------------------------------------------------------------------------------------

async def _declared(uid):
    """[(сервер, контракт)] включённых серверов учётки с `studio/files`; недоступные пропускаются."""
    return await execute(core.personal_catalog(uid, False))


# Files already referenced by the active section histories, including retained MCP results.
SPEECH_TITLE_CHARS = 80
STUDIO_FILE_SOURCES, STUDIO_FILES = core.studio_file_queries(
    images.MCP_PHOTO_TOOLS, tuple(sorted(mcp_sections.VIDEO_TOOLS)), images.MCP_PHOTO_RESULT,
    SPEECH_TITLE_CHARS, protected_policy.record_sql)
STUDIO_PAGE = 100
STUDIO_DELETE_ROUTES = {"photo": "images", "video": "videos", "speech": "speeches", "transcribe": "transcripts",
                        "ocr": "ocr", "translate": "translate"}
STUDIO_SECTIONS = tuple(STUDIO_DELETE_ROUTES)
FileSort = Literal["name", "size", "created", "mtime"]
SortDirection = Literal["asc", "desc"]
MEDIA_SORT_COLUMNS = {"name": "casefold(m.download_name)", "size": "m.size", "created": "m.created", "mtime": "m.created"}


# SQL-поле и порядок для файлов `media m`. У этих файлов известна одна дата, `created`.
media_file_order = core.personal_file_order


def studio_files(uid, *, after="", mid="", section="", project_id=None, limit=STUDIO_PAGE,
                 sort: FileSort = "created", direction: SortDirection = "desc"):
    return core.personal_studio_files(uid, (mid, after, section, project_id), limit, sort, direction)


studio_file_entries = core.personal_studio_entries
local_kind = core.personal_local_kind
stored_preview_kind = core.personal_stored_kind
web_preview = core.personal_web_response
web_document = core.personal_preview_text


@router.get("/servers")
async def servers(request: Request, sections: bool = False):
    """[{sid, name, max_upload, chunk, protected}] серверов учётки с «Моими файлами»; кусок — не больше CHUNK;
    `protected` — защищённый источник: ссылки на файл нет (`create_link` — 409 `protected`)."""
    return await execute(core.personal_servers_view(request, sections))


async def storage(uid) -> list:
    """«Хранилище»: [{sid, name, bytes}] — `total_bytes` личной папки на каждом сервере с «Моими файлами»."""
    return await execute(core.personal_catalog(uid, True))


@router.post("/{sid}/list")
async def list_files(sid: int, body: PathIn, request: Request, after: str = "", section: str = "",
                     sort: FileSort = "created", direction: SortDirection = "desc"):
    return await execute(core.personal_folder(request, sid, "list", body, (after, section, sort, direction)))


@router.post("/{sid}/ticket")
async def ticket(sid: int, body: TicketIn, request: Request):
    """Адрес скачивания или предпросмотра файла."""
    return await execute(core.personal_folder(request, sid, "ticket", body, None))


async def preview_file(session, path, request):
    return await execute(core.personal_remote_preview(session, path, request))


async def render_document_preview(kind, name, content):
    return await execute(core.personal_render_preview(kind, name, content))


@router.get("/0/preview/{mid}")
async def studio_preview(mid: str, request: Request):
    return await execute(core.personal_studio_preview(request, mid))


async def _preview_bytes(uid: int, mid: str, limit: int):
    return await execute(core.personal_preview_bytes(uid, mid, limit))


async def local_source(uid: int, mid: str):
    return await execute(core.personal_local_source(uid, mid))


async def local_preview(uid: int, mid: str, name: str, *, kind=None, page=None):
    return await execute(core.personal_local_preview(uid, mid, name, (kind, page)))


@router.get("/{sid}/download/{encoded}")
async def download(sid: int, encoded: str, request: Request):
    return await execute(core.personal_download_ticket(request, sid, encoded))


@router.put("/{sid}/upload")
async def upload(sid: int, request: Request):
    """Кусок файла: путь — `X-Studio-Name` (encodeURIComponent), `Content-Range: bytes a-b/total`, тело — кусок
    не больше CHUNK. Кусок дальше принятого — 409 `gap` с `size`, с которого продолжить."""
    return await execute(core.personal_upload_chunk(sid, request))


@router.post("/{sid}/mkdir")
async def mkdir(sid: int, body: PathIn, request: Request):
    return await execute(core.personal_folder(request, sid, "mkdir", body, None))


@router.post("/{sid}/delete")
async def delete(sid: int, body: PathIn, request: Request):
    """В корзину сервера: `{id}` записи корзины."""
    return await execute(core.personal_folder(request, sid, "delete", body, None))


@router.post("/{sid}/trash")
async def trash(sid: int, request: Request):
    return await execute(core.personal_folder(request, sid, "trash", None, None))


@router.post("/{sid}/restore")
async def restore(sid: int, body: IdIn, request: Request):
    return await execute(core.personal_folder(request, sid, "restore", body, None))


@router.post("/{sid}/copy")
async def permanent_copy(sid: int, body: CopyIn, request: Request):
    return await execute(core.personal_folder(request, sid, "copy", body, None))


@router.post("/{sid}/zip")
async def zip_files(sid: int, body: ZipIn, request: Request):
    """ZIP папки или файла на сервере → `{url, size}`: адрес скачивания по ticket (Range — докачка)."""
    return await execute(core.personal_folder(request, sid, "zip", body, None))


# ---- личные ссылки -------------------------------------------------------------------------------------------

_plain = core.personal_unseal


@router.post("/{sid}/links")
async def create_link(sid: int, body: PathIn, request: Request):
    """Ссылка на файл на LINK_SEC: `{id, url: "https://<хост>/f#<token>", expires}`. Файл защищённого источника
    (`mcp_servers.protected`) — 409 `protected`: его данные не уходят из Студии ссылкой, свои файлы владелец
    по-прежнему смотрит и скачивает."""
    return await execute(core.personal_link_request(request, sid, body.path))


@router.get("/links")
async def links(request: Request):
    """Свои действующие ссылки, новые первыми."""
    return core.personal_links(request)


@router.delete("/links/{lid}", status_code=204)
async def revoke(lid: str, request: Request):
    return core.personal_revoke(request, lid)


# ---- анонимный вход `/f` -------------------------------------------------------------------------------------

_gone = core.personal_link_gone


_ip = core.personal_ip_digest


# Источнику действующей ссылки всё ещё разрешена выдача с теми же настройками.
_link_source = core.personal_source


# (Session владельца, путь, имя) действующей ссылки.
_resolve = core.personal_resolve_session
_require_live_link = core.personal_require_link


@asynccontextmanager
def _link_slot(lid, ip):
    return stream(core.personal_link_slot(lid, ip))


async def _link_content(session, path, snapshot=None, *, expected_size=None):
    """Hash the exact full response. Save those same bytes when serving a download."""
    return await execute(core.personal_link_content(session, path, snapshot, expected_size))


async def _link_metadata(session, row, path):
    await execute(core.personal_link_metadata(session, row, path))


_drop_snapshot = core.personal_drop_snapshot
close_link_snapshots = core.personal_clear_snapshots


@asynccontextmanager
def _link_snapshot(session, row, path, key, expires):
    return stream(core.personal_snapshot_context(session, row, path, key, expires))


async def _verified(body, request):
    return await execute(core.personal_verify_link(state.DB, body, request))


@public.api_route("/f", methods=["GET", "HEAD"])
async def page():
    return core.chat_public_page(True)


@public.post("/f/check")
async def check(body: TokenIn, request: Request):
    return await execute(core.personal_inspect_link(body, request, None))


@public.post("/f/open", status_code=204)
async def open_link(body: TokenIn, request: Request):
    return await execute(core.personal_open_link(body, request))


@public.get("/f/file")
async def link_file(request: Request):
    return await execute(core.personal_link_download(request))
