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
import base64
from contextlib import AsyncExitStack, asynccontextmanager
import hashlib
import json
import logging
import math
import re
import secrets
import shutil
import tempfile
from types import SimpleNamespace
from typing import Literal
from urllib.parse import quote, unquote
import uuid

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
import httpx
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import auth
import audio
import chat_shares
import clock
import documents
import email_accounts
import forms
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
import security_log
import state
import upstream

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
RANGE_RE = re.compile(r"bytes (\d{1,15})-(\d{1,15})/(\d{1,15})")
EMPTY_RANGE = "bytes */0"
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


def _path(value, *, root=False):
    """Путь от личной папки через `/`: без `..`, `\\` и управляющих; пустой — сама папка (только `root`)."""
    if not isinstance(value, str) or len(value) > PATH_MAX or "\\" in value or not value.isprintable():
        raise mcp.refused("Неверный путь", "invalid", 422)
    parts = [part for part in value.split("/") if part not in ("", ".")]
    if ".." in parts or (not parts and not root):
        raise mcp.refused("Неверный путь", "invalid", 422)
    return "/".join(parts)


def _b64(path):
    return base64.urlsafe_b64encode(path.encode()).decode().rstrip("=")


def _name(value):
    return value if isinstance(value, str) and 0 < len(value) <= NAME_MAX and value.isprintable() and "/" not in value \
        else None


def _size(value):
    return value if type(value) is int and value >= 0 else 0


async def _features(item, uid):
    """(Session, контракт `studio/files`) включённого сервера учётки; без контракта — 404."""
    if not item["enabled"]:
        raise _not_found("Подключение MCP выключено")
    session = mcp.Session(item, uid=uid)
    try:
        files = (await mcp_contracts.server_features(session)).files
    except BaseException:
        await session.close()
        raise
    if files is None:
        await session.close()
        raise _not_found("У сервера MCP нет «Моих файлов»")
    return session, files


@asynccontextmanager
async def _server(request, sid):
    uid = request.state.user.id
    session, files = await _features(mcp.row(uid, sid), uid)
    try:
        yield session, files
    finally:
        await session.close()


async def _post(session, route, body, reply_max=mcp_contracts.REPLY_MAX, timeout=mcp.TIMEOUT):
    code, reply = await mcp_contracts.call(session, "POST", f"/files/{route}", content=json.dumps(body).encode(),
                                           content_type="application/json", reply_max=reply_max, timeout=timeout)
    if code != 200:
        raise mcp_contracts._failed(code, reply)
    return reply if isinstance(reply, (dict, list)) else {}


def file_timestamp(value):
    """Unix seconds in the range supported by the browser's Date."""
    return value if type(value) in (int, float) and -8_640_000_000_000 <= value <= 8_640_000_000_000 else None


def _file_entry(entry, name):
    mtime = file_timestamp(entry.get("mtime"))
    created = file_timestamp(entry.get("created"))
    folder = entry.get("dir") is True
    counts = {key: entry[key] for key in ("files", "folders")
              if folder and type(entry.get(key)) is int and entry[key] >= 0}
    return {"name": name, "dir": folder, "size": _size(entry.get("size")),
            "mtime": mtime if mtime is not None and mtime >= 0 else None,
            **({"expires_at": file_timestamp(entry["expires_at"])} if "expires_at" in entry and not folder else {}),
            **({"created": created} if created is not None else {}), **counts}


def _listing(reply, path):
    reply = reply if isinstance(reply, dict) else {}
    entries = []
    for entry in reply.get("entries") if isinstance(reply.get("entries"), list) else []:
        name = _name(entry.get("name")) if isinstance(entry, dict) else None
        if name is None:
            continue
        entries.append(_file_entry(entry, name))
        if len(entries) >= ENTRIES_MAX:
            break
    return {"path": path, "total_bytes": _size(reply.get("total_bytes")), "entries": entries,
            **({"zip_exclude": True} if reply.get("zip_exclude") is True else {})}


async def _entry(session, path, *, timeout=mcp.TIMEOUT):
    """Запись файла `path` из списка его папки (имя, размер); нет или папка — 404."""
    parent, _, name = path.rpartition("/")
    reply = await _post(session, "list", {"path": parent}, LIST_MAX, timeout=timeout)
    entries = reply.get("entries") if isinstance(reply, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and _name(entry.get("name")) == name and entry.get("dir") is not True:
            return _file_entry(entry, name)
    raise _not_found("Файла нет на сервере MCP")


# ---- ticket скачивания ---------------------------------------------------------------------------------------

PREVIEW_MAX = 16 << 20
PREVIEW_MEDIA = {suffix: mime for mime, suffix in media.EXT.items() if mime.startswith(("image/", "audio/", "video/"))}
PREVIEW_MEDIA[".jpeg"] = "image/jpeg"
PREVIEW_TEXT = set(documents.SUFFIXES) | {".srt", ".vtt"}
OFFICE_CACHE = {}
WEB_PREVIEW_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; "
                   "font-src data:; media-src data:; frame-src 'none'; object-src 'none'; base-uri 'none'; "
                   "form-action 'none'; frame-ancestors 'self'; sandbox allow-scripts")


def preview_kind(path):
    suffix = "." + path.rpartition("/")[2].rpartition(".")[2].lower()
    if suffix in PREVIEW_MEDIA:
        return PREVIEW_MEDIA[suffix]
    if suffix == ".pdf":
        return "pdf"
    return "text" if suffix in PREVIEW_TEXT else ""


def _ticket(session, kind, value):
    raw = json.dumps([session.uid, session.sid, mcp_sources.stamp(session.stamp), kind, clock.NOW(), value],
                     ensure_ascii=False)
    return f"/api/my-files/{session.sid}/download/{security.encrypt(raw).decode()}"


def _redeem(request, sid, encoded):
    uid = request.state.user.id
    try:
        if len(encoded) > TICKET_MAX:
            raise ValueError
        owner, server, stamp, kind, issued, value = json.loads(security.decrypt(encoded.encode()))
        if owner != uid or server != sid or kind not in ("file", "zip", "preview") or not 0 <= clock.NOW() - issued <= TICKET_SEC:
            raise ValueError
        item = mcp.row(uid, sid)
        if not item["enabled"] or stamp != mcp_sources.stamp(item["secret_enc"]):
            raise ValueError
    except (InvalidToken, TypeError, ValueError, HTTPException):
        raise _not_found() from None
    return mcp.Session(item, uid=uid), kind, value


async def _stream(session, route, extra, request, name, missing, *, inline=None):
    """Файл сервера потоком через Studio: Range, всегда вложением (`application/octet-stream`, `nosniff`,
    песочница CSP). Сервер ответил 404 — `missing()`."""
    headers = {**session.headers(rpc=False), **extra, "Accept-Encoding": "identity"}
    value = request.headers.get("range", "")
    if value:
        if len(value) > 64 or not media.RANGE_RE.fullmatch(value):
            return Response(status_code=416)
        headers["Range"] = value
    async with AsyncExitStack() as stack:
        stack.push_async_callback(session.close)
        try:
            response = await stack.enter_async_context(upstream.stream(
                SimpleNamespace(id=session.sid), "GET", mcp_sections.endpoint(session, route), keyless=True,
                headers=headers, timeout=mcp.TIMEOUT))
        except (httpx.HTTPError, upstream.UpstreamRefused, ValueError):
            raise mcp.refused("Файл MCP недоступен") from None
        outgoing = {key: response.headers[key] for key in ("content-length", "content-range", "accept-ranges")
                    if key in response.headers}
        if response.status_code == 416:
            return Response(status_code=416, headers={k: v for k, v in outgoing.items() if k != "content-length"})
        if response.status_code == 404:
            raise missing()
        length = outgoing.get("content-length", "")
        if (response.status_code not in (200, 206) or response.headers.get("content-encoding", "identity") != "identity"
                or (length and not re.fullmatch(r"[0-9]{1,15}", length))):
            raise mcp.refused("Файл MCP недоступен")
        outgoing.update({"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
                         "Content-Security-Policy": "default-src 'none'; sandbox"})
        if inline is None:
            outgoing["Content-Disposition"] = media.disposition(name)

        async def chunks():
            try:
                async for chunk in response.aiter_bytes(chunk_size=media.CHUNK):
                    digest = getattr(getattr(request, "state", None), "digest", None)
                    if digest and not lock_policy.stream_live(digest, session.uid):
                        return
                    item = mcp.row(session.uid, session.sid)
                    if not item["enabled"] or item["secret_enc"] != session.stamp:
                        return
                    yield chunk
            except httpx.HTTPError:
                raise ConnectionError("MCP file transfer was interrupted") from None

        return mcp_sections.ArtifactStream(stack.pop_all(), chunks(), media_type=inline or "application/octet-stream",
                                           status_code=response.status_code, headers=outgoing)


# ---- «Мои файлы» ---------------------------------------------------------------------------------------------

async def _declared(uid):
    """[(сервер, контракт)] включённых серверов учётки с `studio/files`; недоступные пропускаются."""
    async def one(item):
        try:
            session, files = await _features(item, uid)
        except Exception:                        # сбой одного сервера не роняет ответ; текст исключения — никуда
            return None
        await session.close()
        return item, files

    found = await asyncio.gather(*(one(item) for item in mcp.servers(uid, enabled_only=True)))
    return [pair for pair in found if pair is not None]


# Files already referenced by the active section histories, including retained MCP results.
SPEECH_TITLE_CHARS = 80
STUDIO_FILE_SOURCES = f"""
WITH section_files(id, section, protected, title, record_id) AS (
    SELECT f.media_id, j.section, COALESCE(s.protected, 1), NULL,
      CASE WHEN (j.section = 'photo' AND j.tool IN {images.MCP_PHOTO_TOOLS} AND m.mime LIKE 'image/%')
             OR (j.section = 'video' AND j.tool IN {tuple(sorted(mcp_sections.VIDEO_TOOLS))} AND m.mime LIKE 'video/%')
      THEN f.media_id END
      FROM mcp_section_files f JOIN mcp_section_jobs j ON j.id = f.job_id
      JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id
      LEFT JOIN mcp_servers s ON s.id = j.server_id
      WHERE f.user_id = :uid AND f.media_id IS NOT json_extract(j.result, '$.video.source_media_id')
      AND {images.MCP_PHOTO_RESULT}
      AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = f.media_id AND g.user_id = f.user_id)
    UNION ALL SELECT media_id, 'photo', 0, NULL, id FROM images WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT media_id, 'video', 0, NULL, id FROM videos WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT media_id, 'speech', {protected_policy.record_sql('speeches')},
      substr(text, 1, {SPEECH_TITLE_CHARS + 1}), id FROM speeches WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT result_media_id, 'transcribe', {protected_policy.record_sql('transcripts')}, name, id
      FROM transcripts WHERE user_id = :uid AND deleted IS NULL
    UNION ALL SELECT f.media_id, 'transcribe', {protected_policy.record_sql('transcripts')}, NULL, transcripts.id
      FROM transcript_files f JOIN transcripts ON transcripts.id = f.transcript_id AND transcripts.user_id = f.user_id
      WHERE f.user_id = :uid AND transcripts.deleted IS NULL
    UNION ALL SELECT source_media_id, 'ocr', {protected_policy.record_sql('scans')}, NULL, id
      FROM scans WHERE user_id = :uid AND deleted IS NULL AND origin = 'section'
    UNION ALL SELECT source_media_id, 'translate', {protected_policy.record_sql('translations')}, NULL, id
      FROM translations WHERE user_id = :uid AND deleted IS NULL
), chat_files(id, project_id, protected) AS (
    SELECT a.media_id, c.project_id, c.protected_used FROM attachments a JOIN messages m ON m.id = a.message_id
      JOIN chats c ON c.id = m.chat_id WHERE a.user_id = :uid AND c.user_id = :uid AND c.deleted IS NULL
    UNION ALL SELECT f.media_id, c.project_id, c.protected_used FROM chat_media f JOIN chats c ON c.id = f.chat_id
      WHERE f.user_id = :uid AND c.user_id = :uid AND c.deleted IS NULL AND f.deleted IS NULL
), files(id, section, project_id, protected, title, record_id) AS (
    SELECT id, section, NULL, protected, title, record_id FROM section_files
    UNION ALL SELECT id, 'chat', project_id, protected, NULL, NULL FROM chat_files
)
"""
STUDIO_FILES = STUDIO_FILE_SOURCES + """
SELECT m.id, m.download_name, m.mime, m.size, m.created, m.rel_path, MIN(f.section) AS section,
       MAX(f.protected) AS protected, MAX(f.title) AS title,
       json_group_array(DISTINCT f.record_id) FILTER (WHERE f.section = :section AND f.record_id IS NOT NULL) AS delete_ids
FROM files f
JOIN media m ON m.id = f.id AND m.user_id = :uid
{where}
GROUP BY m.id ORDER BY {order} LIMIT :limit
"""
STUDIO_PAGE = 100
STUDIO_DELETE_ROUTES = {"photo": "images", "video": "videos", "speech": "speeches", "transcribe": "transcripts",
                        "ocr": "ocr", "translate": "translate"}
STUDIO_SECTIONS = tuple(STUDIO_DELETE_ROUTES)
FileSort = Literal["name", "size", "created", "mtime"]
SortDirection = Literal["asc", "desc"]
MEDIA_SORT_COLUMNS = {"name": "casefold(m.download_name)", "size": "m.size", "created": "m.created", "mtime": "m.created"}


def media_file_order(sort: FileSort, direction: SortDirection) -> tuple[str, str, str]:
    """SQL-поле и порядок для файлов `media m`. У этих файлов известна одна дата, `created`."""
    key = MEDIA_SORT_COLUMNS[sort]
    order, after = ("ASC", ">") if direction == "asc" else ("DESC", "<")
    return key, f"{key} {order}, m.id {order}", after


def studio_files(uid, *, after="", mid="", section="", project_id=None, limit=STUDIO_PAGE,
                 sort: FileSort = "created", direction: SortDirection = "desc"):
    key, order, later = media_file_order(sort, direction)
    filters = []
    args = {"uid": uid, "limit": limit, "section": section}
    if mid:
        filters.append("m.id = :mid")
        args["mid"] = mid
    elif after:
        cursor = state.DB.execute(f"SELECT {key} FROM media m WHERE m.user_id = ? AND m.id = ?", (uid, after)).fetchone()
        if cursor is None:
            raise _not_found()
        filters.append(f"({key}, m.id) {later} (:value, :after)")
        args.update(value=cursor[0], after=after)
    if section:
        filters.append("f.section = :section")
    if project_id:
        filters.append("f.project_id = :project")
        args["project"] = project_id
    where = "WHERE " + " AND ".join(filters) if filters else ""
    return state.DB.execute(STUDIO_FILES.format(where=where, order=order), args).fetchall()


def studio_file_entries(uid, after, section="", *, sort: FileSort = "created", direction: SortDirection = "desc"):
    rows = studio_files(uid, after=after, section=section, limit=STUDIO_PAGE + 1, sort=sort, direction=direction)
    entries = []
    route = STUDIO_DELETE_ROUTES.get(section)
    for row in rows[:STUDIO_PAGE]:
        source = f"/api/media/{row['id']}"
        name = row["download_name"]
        title = row["title"]
        if title and row["section"] == "speech":
            prefix = " ".join(title[:SPEECH_TITLE_CHARS].split())
            title = prefix + "…" if prefix and len(title) > SPEECH_TITLE_CHARS else prefix
        kind = local_kind(name, row["mime"])
        url = f"/api/my-files/0/preview/{row['id']}" if kind in ("pdf", "text") else source
        delete_urls = [f"/api/{route}/{quote(record_id, safe='')}" for record_id in json.loads(row["delete_ids"])] if route else []
        entries.append({"id": row["id"], "name": name, "dir": False, "size": row["size"], "section": row["section"],
                        "created": row["created"], "mtime": row["created"],
                        **({"title": title} if title else {}),
                        **({"protected": True} if row["protected"] else {}),
                        **({"delete_urls": delete_urls} if delete_urls else {}),
                        "download": source + "?download=1", "preview": {"url": url, "kind": kind} if kind else None})
    return {"path": "", "entries": entries, "next": rows[STUDIO_PAGE - 1]["id"] if len(rows) > STUDIO_PAGE else None}


def local_kind(name: str, mime: str) -> str:
    kind = mime if mime in PREVIEW_MEDIA.values() else preview_kind(name)
    return kind if kind in ("pdf", "text") or kind == mime else ""


def stored_preview_kind(name: str, mime: str) -> str:
    if mime in ("text/plain", "text/html", "image/svg+xml", "application/octet-stream"):
        if name.lower().endswith((".html", ".htm")):
            return "html"
        if name.lower().endswith(".svg"):
            return "svg"
    return local_kind(name, mime) or ("text" if mime == "text/plain" else "")


def web_preview(document):
    return Response(document, media_type="text/html", headers={"Content-Security-Policy": WEB_PREVIEW_CSP,
                    "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def web_document(kind, text):
    return '<!doctype html><meta charset="utf-8"><body style="margin:0">' + text if kind == "svg" else text


@router.get("/servers")
async def servers(request: Request, sections: bool = False):
    """[{sid, name, max_upload, chunk, protected}] серверов учётки с «Моими файлами»; кусок — не больше CHUNK;
    `protected` — защищённый источник: ссылки на файл нет (`create_link` — 409 `protected`)."""
    uid = request.state.user.id
    items = [{"sid": item["id"], "name": item["name"], "max_upload": files["max_upload"],
              "chunk": min(files["chunk"], CHUNK), "protected": bool(item["protected"])}
             for item, files in await _declared(uid)]
    if studio_files(uid, limit=1):
        studio = {"sid": 0, "name": "Студия", "local": True}
        if sections:
            found = {row[0] for row in state.DB.execute(STUDIO_FILE_SOURCES +
                     " SELECT DISTINCT f.section FROM section_files f JOIN media m ON m.id = f.id WHERE m.user_id = :uid",
                     {"uid": uid})}
            studio["sections"] = [s for s in STUDIO_SECTIONS if s in found]
        items.append(studio)
    return items


async def storage(uid) -> list:
    """«Хранилище»: [{sid, name, bytes}] — `total_bytes` личной папки на каждом сервере с «Моими файлами»."""
    async def one(item):
        session = mcp.Session(item, uid=uid)
        try:
            reply = await _post(session, "list", {"path": ""}, LIST_MAX, timeout=STORAGE_SEC)
        except Exception:
            return None
        finally:
            await session.close()
        return {"sid": item["id"], "name": item["name"], "bytes": _listing(reply, "")["total_bytes"]}

    found = await asyncio.gather(*(one(item) for item, _ in await _declared(uid)))
    return [row for row in found if row is not None]


@router.post("/{sid}/list")
async def list_files(sid: int, body: PathIn, request: Request, after: str = "", section: str = "",
                     sort: FileSort = "created", direction: SortDirection = "desc"):
    if sid == 0:
        if body.path or (after and not ID_RE.fullmatch(after)):
            raise _not_found()
        return studio_file_entries(request.state.user.id, after, section, sort=sort, direction=direction)
    path = _path(body.path, root=True)
    async with _server(request, sid) as (session, _):
        listed = _listing(await _post(session, "list", {"path": path}, LIST_MAX), path)
        for entry in listed["entries"]:
            if not entry["dir"]:
                entry["preview_kind"] = preview_kind(entry["name"])
        return listed


@router.post("/{sid}/ticket")
async def ticket(sid: int, body: TicketIn, request: Request):
    """Адрес скачивания или предпросмотра файла."""
    path = _path(body.path)
    async with _server(request, sid) as (session, _):
        if not body.preview:
            return {"url": _ticket(session, "file", path)}
        kind = preview_kind(path)
        if not kind:
            raise mcp.refused("Для этого формата нет предпросмотра", "invalid", 422)
        return {"url": _ticket(session, "preview", path), "kind": kind}


async def preview_file(session, path, request):
    kind = preview_kind(path)
    if not kind:
        await session.close()
        raise _not_found()
    name = path.rpartition("/")[2]
    headers = {"X-Studio-Path": _b64(path)}
    if kind not in ("pdf", "text"):
        return await _stream(session, "/files/content", headers, request, name, _not_found, inline=kind)
    # Render PDF and extract other documents on Studio. The original document is only served as an attachment.
    stream = await _stream(session, "/files/content", headers, SimpleNamespace(headers={}, state=getattr(request, "state", None)),
                           name, _not_found)
    if not isinstance(stream, mcp_sections.ArtifactStream):
        raise _not_found()
    content = bytearray()
    try:
        async for chunk in stream.body_iterator:
            if len(content) + len(chunk) > PREVIEW_MAX:
                raise mcp.refused("Файл слишком велик для предпросмотра", "too_large", 413)
            content.extend(chunk)
    except ConnectionError:
        raise _not_found() from None
    finally:
        await stream.stack.aclose()
    return await render_document_preview(kind, name, bytes(content))


async def render_document_preview(kind, name, content):
    response_headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    try:
        if kind == "pdf":
            png = await asyncio.to_thread(ocr_render.render_page, content, 0)
            return Response(png, media_type="image/png", headers=response_headers)
        if name.lower().endswith((".srt", ".vtt")):
            name += ".txt"
        text = await asyncio.to_thread(documents.extract, name, content)
    except (documents.DocumentError, ocr_render.ScanError):
        raise mcp.refused("Не удалось открыть предпросмотр файла", "invalid", 422) from None
    return JSONResponse({"text": text[:60_000]}, headers=response_headers)


@router.get("/0/preview/{mid}")
async def studio_preview(mid: str, request: Request):
    uid = request.state.user.id
    rows = studio_files(uid, mid=mid, limit=1) if ID_RE.fullmatch(mid) else []
    if not rows:
        raise _not_found()
    return await local_preview(uid, mid, rows[0]["download_name"])


async def _preview_bytes(uid: int, mid: str, limit: int):
    path = media.path(uid, mid)

    def read():
        with path.open("rb") as file:
            return file.read(limit + 1)

    try:
        content = await asyncio.to_thread(read)
    except FileNotFoundError:
        raise _not_found() from None
    except OSError:
        raise mcp.refused("хранилище недоступно", "storage", 503) from None
    if len(content) > limit:
        raise mcp.refused("Файл слишком велик для предпросмотра", "too_large", 413)
    return content


async def local_source(uid: int, mid: str):
    content = await _preview_bytes(uid, mid, media.WEB_PREVIEW_MAX)
    try:
        return JSONResponse({"text": content.decode("utf-8-sig")}, headers={"Cache-Control": "no-store"})
    except UnicodeDecodeError:
        raise mcp.refused("Не удалось открыть предпросмотр файла", "invalid", 422) from None


async def local_preview(uid: int, mid: str, name: str, *, kind=None, page=None):
    kind = kind or preview_kind(name)
    if kind not in ("pdf", "text", "html", "svg", "office"):
        raise _not_found()
    is_web = kind in ("html", "svg")
    if kind == "office":
        key, now = (uid, mid), clock.NOW()
        for expired in [item for item, (until, _) in OFFICE_CACHE.items() if until <= now]:
            del OFFICE_CACHE[expired]
        kept = OFFICE_CACHE.get(key)
        if kept is None:
            content = await _preview_bytes(uid, mid, office_preview.LIMIT)
            try:
                content = await office_preview.convert(content, "." + name.rsplit(".", 1)[-1].lower())
            except office_preview.PreviewError:
                raise mcp.refused("Не удалось открыть предпросмотр файла", "invalid", 422) from None
            while len(OFFICE_CACHE) >= 4:
                del OFFICE_CACHE[next(iter(OFFICE_CACHE))]
            OFFICE_CACHE[key] = (clock.NOW() + 120, content)
        else:
            content = kept[1]
        page = page or 1
    else:
        content = await _preview_bytes(uid, mid, media.WEB_PREVIEW_MAX if is_web else PREVIEW_MAX)
    if page is not None and kind in ("pdf", "office"):
        try:
            pages = await asyncio.to_thread(ocr_render.pdf_page_count, content)
            if not 1 <= page <= pages:
                raise _not_found()
            png = await asyncio.to_thread(ocr_render.render_page, content, page - 1)
        except ocr_render.ScanError:
            raise mcp.refused("Не удалось открыть предпросмотр файла", "invalid", 422) from None
        return Response(png, media_type="image/png", headers={"X-Studio-Pages": str(pages),
                        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
    if is_web:
        try:
            return web_preview(web_document(kind, content.decode("utf-8-sig")))
        except UnicodeDecodeError:
            raise mcp.refused("Не удалось открыть предпросмотр файла", "invalid", 422) from None
    if kind == "text" and preview_kind(name) != "text":
        name += ".txt"
    return await render_document_preview(kind, name, content)


@router.get("/{sid}/download/{encoded}")
async def download(sid: int, encoded: str, request: Request):
    session, kind, value = _redeem(request, sid, encoded)
    if kind == "preview" and isinstance(value, str):
        return await preview_file(session, value, request)
    if kind == "file" and isinstance(value, str):
        route, extra, name = "/files/content", {"X-Studio-Path": _b64(value)}, value.rpartition("/")[2]
    elif kind == "zip" and isinstance(value, list) and len(value) == 2 and ID_RE.fullmatch(str(value[0])):
        route, extra, name = f"/files/zip/{value[0]}", {}, str(value[1])
    else:
        await session.close()
        raise _not_found()
    return await _stream(session, route, extra, request, name, _not_found)


@router.put("/{sid}/upload")
async def upload(sid: int, request: Request):
    """Кусок файла: путь — `X-Studio-Name` (encodeURIComponent), `Content-Range: bytes a-b/total`, тело — кусок
    не больше CHUNK. Кусок дальше принятого — 409 `gap` с `size`, с которого продолжить."""
    path = _path(unquote(request.headers.get("x-studio-name", "")))
    header = request.headers.get("content-range", "")
    found = RANGE_RE.fullmatch(header)
    if header == EMPTY_RANGE:
        start, end, total = 0, -1, 0
    elif found:
        start, end, total = map(int, found.groups())
        if not start <= end < total:
            raise mcp.refused("Неверный Content-Range", "invalid", 422)
    else:
        raise mcp.refused("Нужен Content-Range: bytes a-b/total", "invalid", 422)
    if end - start + 1 > CHUNK:
        raise mcp.refused("Кусок больше предела", "too_big", 413)
    data = await forms.read_body(request, CHUNK)
    if len(data) != end - start + 1:
        raise mcp.refused("Длина куска не совпадает с Content-Range", "invalid", 422)
    async with _server(request, sid) as (session, files):
        if total > files["max_upload"]:
            raise mcp.refused("Файл больше предела сервера MCP", "too_big", 413)
        headers = {"X-Studio-Path": _b64(path), "Content-Range": header}
        for name in ("X-Studio-Upload-Id", "X-Studio-Upload-Checksum"):
            if value := request.headers.get(name):
                headers[name] = value
        code, reply = await mcp_contracts.call(
            session, "PUT", "/files/upload", content=data, headers=headers,
            timeout=mcp.TIMEOUT + math.ceil(len(data) / (512 << 10)))
    if code == 409 and isinstance(reply, dict) and type(reply.get("size")) is int:
        raise HTTPException(409, {"code": "gap", "message": "Продолжите загрузку с принятого места",
                                  "size": _size(reply["size"])})
    if code != 200:
        raise mcp_contracts._failed(code, reply)
    reply = reply if isinstance(reply, dict) else {}
    return {"done": reply.get("done") is True, "size": _size(reply.get("size"))}


@router.post("/{sid}/mkdir")
async def mkdir(sid: int, body: PathIn, request: Request):
    async with _server(request, sid) as (session, _):
        reply = await _post(session, "mkdir", {"path": _path(body.path)})
    return {"path": reply.get("path") if isinstance(reply.get("path"), str) else ""}


@router.post("/{sid}/delete")
async def delete(sid: int, body: PathIn, request: Request):
    """В корзину сервера: `{id}` записи корзины."""
    async with _server(request, sid) as (session, _):
        reply = await _post(session, "delete", {"path": _path(body.path)})
    return {"id": reply.get("id") if isinstance(reply.get("id"), str) else ""}


@router.post("/{sid}/trash")
async def trash(sid: int, request: Request):
    async with _server(request, sid) as (session, _):
        reply = await _post(session, "trash", {}, LIST_MAX)
    return [{"id": item["id"], "path": item["path"], "deleted": item.get("deleted"), "size": _size(item.get("size"))}
            for item in (reply if isinstance(reply, list) else [])[:ENTRIES_MAX]
            if isinstance(item, dict) and isinstance(item.get("id"), str) and ID_RE.fullmatch(item["id"])
            and isinstance(item.get("path"), str)]


@router.post("/{sid}/restore")
async def restore(sid: int, body: IdIn, request: Request):
    async with _server(request, sid) as (session, _):
        reply = await _post(session, "restore", {"id": body.id})
    return {"path": reply.get("path") if isinstance(reply.get("path"), str) else ""}


@router.post("/{sid}/copy")
async def permanent_copy(sid: int, body: CopyIn, request: Request):
    data = {"path": _path(body.path), "destination": _path(body.destination, root=True)}
    if body.artifact_id:
        data["artifact_id"] = body.artifact_id
    async with _server(request, sid) as (session, _):
        reply = await _post(session, "copy", data, timeout=ZIP_SEC)
        return {"path": _path(reply.get("path"))}


@router.post("/{sid}/zip")
async def zip_files(sid: int, body: ZipIn, request: Request):
    """ZIP папки или файла на сервере → `{url, size}`: адрес скачивания по ticket (Range — докачка)."""
    path = _path(body.path, root=True)
    async with _server(request, sid) as (session, _):
        if any(not _name(name) or name in (".", "..") for name in body.exclude):
            raise mcp.refused("Неверное имя файла", "invalid", 422)
        data = {"path": path, **({"exclude": body.exclude} if body.exclude else {})}
        reply = await _post(session, "zip", data, timeout=ZIP_SEC)
        zid = reply.get("id")
        if not isinstance(zid, str) or not ID_RE.fullmatch(zid):
            raise mcp.refused("MCP не вернул архив")
        name = (path.rpartition("/")[2] or "files") + ".zip"
        return {"url": _ticket(session, "zip", [zid, name]), "size": _size(reply.get("size"))}


# ---- личные ссылки -------------------------------------------------------------------------------------------

def _expire():
    state.DB.execute("DELETE FROM file_links WHERE expires <= ?", (clock.NOW(),))


def _plain(value):
    try:
        return security.decrypt(value.encode())
    except (InvalidToken, ValueError):
        return None


@router.post("/{sid}/links")
async def create_link(sid: int, body: PathIn, request: Request):
    """Ссылка на файл на LINK_SEC: `{id, url: "https://<хост>/f#<token>", expires}`. Файл защищённого источника
    (`mcp_servers.protected`) — 409 `protected`: его данные не уходят из Студии ссылкой, свои файлы владелец
    по-прежнему смотрит и скачивает."""
    uid = request.state.user.id
    path = _path(body.path)
    if mcp.row(uid, sid)["protected"]:
        raise mcp.refused(PROTECTED, "protected", 409)
    async with _server(request, sid) as (session, _):
        entry = await _entry(session, path)
        async with _link_slot(f"owner:{uid}", _ip(request)):
            try:
                digest, size = await _link_content(session, path, expected_size=entry["size"])
            except HTTPException:
                raise mcp.refused("Файл MCP недоступен") from None
        stamp = mcp_sources.stamp(session.stamp)
    auth.recheck(request)
    item = mcp.row(uid, sid)
    if not item["enabled"] or item["protected"] or mcp_sources.stamp(item["secret_enc"]) != stamp:
        raise mcp.refused("Файл MCP недоступен")
    _expire()
    active = state.DB.execute("SELECT COUNT(*) FROM file_links WHERE user_id = ? AND revoked IS NULL",
                              (uid,)).fetchone()[0]
    if active >= LINKS_MAX:
        raise mcp.refused("Слишком много действующих ссылок — отзовите ненужные", "links", 409)
    token, lid, now = secrets.token_urlsafe(32), uuid.uuid4().hex, clock.NOW()
    state.DB.execute("INSERT INTO file_links(id, token_hash, user_id, server_id, stamp, path_enc, name_enc, size,"
                     " mtime, created, expires, content_digest) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (lid, security.digest(token), uid, sid, stamp, security.encrypt(path).decode(),
                      security.encrypt(entry["name"]).decode(), size, entry["mtime"], now, now + LINK_SEC,
                      security.encrypt(digest).decode()))
    security_log.record(uid, "file_link_create", digest=request.state.digest, ip=auth.client_ip(request))
    log.info("пользователь %d: ссылка на файл %s, mcp %d", uid, lid[:8], sid)
    origin = auth.request_origin(request) or state.CFG.origin.rstrip("/")
    return {"id": lid, "url": f"{origin}/f#{token}", "expires": now + LINK_SEC}


@router.get("/links")
async def links(request: Request):
    """Свои действующие ссылки, новые первыми."""
    _expire()
    rows = state.DB.execute("SELECT l.*, s.name AS server FROM file_links l JOIN mcp_servers s ON s.id = l.server_id"
                            " WHERE l.user_id = ? AND l.revoked IS NULL ORDER BY l.created DESC",
                            (request.state.user.id,)).fetchall()
    import project_links
    result = [{"id": row["id"], "sid": row["server_id"], "server": row["server"], "name": _plain(row["name_enc"]) or "",
               "size": row["size"], "created": row["created"], "expires": row["expires"]} for row in rows]
    return sorted([*result, *project_links.links(request)], key=lambda r: r["created"], reverse=True)


@router.delete("/links/{lid}", status_code=204)
async def revoke(lid: str, request: Request):
    uid = request.state.user.id
    done = state.DB.execute("UPDATE file_links SET revoked = ? WHERE id = ? AND user_id = ? AND revoked IS NULL"
                            " AND expires > ?", (clock.NOW(), lid, uid, clock.NOW())).rowcount
    if not done and not state.DB.execute("DELETE FROM project_links WHERE id=? AND user_id=?", (lid, uid)).rowcount:
        raise _not_found("Ссылки нет")
    security_log.record(uid, "file_link_revoke", digest=request.state.digest, ip=auth.client_ip(request))
    log.info("пользователь %d: ссылка на файл %s отозвана", uid, lid[:8])
    return Response(status_code=204)


# ---- анонимный вход `/f` -------------------------------------------------------------------------------------

def _gone():
    return HTTPException(404, {"code": "file_gone", "message": GONE}, headers=chat_shares.PUBLIC_HEADERS)


def _ip(request):
    return security.digest(auth.client_ip(request))


def _attempt(request):
    """Попытка резервируется до ожидания (как у `email_accounts.throttle`); удача её возвращает."""
    try:
        email_accounts.throttle("file_link", _ip(request), FAILS, FAIL_SEC)
    except HTTPException:
        raise HTTPException(429, {"code": "file_locked", "message": "слишком много попыток — подождите 15 минут"},
                            headers=chat_shares.PUBLIC_HEADERS) from None


def _live(clause, value):
    return state.DB.execute(f"SELECT l.* FROM file_links l JOIN users u ON u.id = l.user_id WHERE {clause} = ?"
                            " AND l.content_digest IS NOT NULL AND l.revoked IS NULL AND l.expires > ? AND u.disabled = 0",
                            (value, clock.NOW())).fetchone()


def _link_source(row):
    """Источнику действующей ссылки всё ещё разрешена выдача с теми же настройками."""
    if row is None:
        raise _gone()
    try:
        item = mcp.row(row["user_id"], row["server_id"])
    except HTTPException:
        raise _gone() from None
    if not item["enabled"] or item["protected"]:
        raise _gone()
    return item


def _resolve(row):
    """(Session владельца, путь, имя) действующей ссылки."""
    item = _link_source(row)
    path, name = _plain(row["path_enc"]), _plain(row["name_enc"])
    if mcp_sources.stamp(item["secret_enc"]) != row["stamp"] or not path or not name:
        raise _gone()
    return mcp.Session(item, uid=row["user_id"]), path, name


def _require_live_link(lid, session):
    item = _link_source(_live("l.id", lid))
    if item["secret_enc"] != session.stamp or item["url"] != session.url:
        raise _gone()


@asynccontextmanager
async def _link_slot(lid, ip):
    if lid in LINK_OPEN_IDS or ip in LINK_OPEN_IPS or len(LINK_OPEN_IDS) >= LINK_OPENS_MAX:
        raise HTTPException(429, {"code": "file_busy", "message": "Подождите, пока завершится скачивание"},
                            headers=chat_shares.PUBLIC_HEADERS | {"Retry-After": "2"})
    LINK_OPEN_IDS.add(lid)
    LINK_OPEN_IPS.add(ip)
    try:
        yield
    finally:
        LINK_OPEN_IDS.remove(lid)
        LINK_OPEN_IPS.remove(ip)


async def _link_content(session, path, snapshot=None, *, expected_size=None):
    """Hash the exact full response. Save those same bytes when serving a download."""
    digest, size = hashlib.sha256(), 0
    headers = {**session.headers(rpc=False), "X-Studio-Path": _b64(path), "Accept-Encoding": "identity"}
    try:
        async with asyncio.timeout(LINK_DOWNLOAD_SEC), upstream.stream(
                SimpleNamespace(id=session.sid), "GET", mcp_sections.endpoint(session, "/files/content"),
                keyless=True, headers=headers, timeout=mcp.TIMEOUT) as response:
            if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                raise _gone()
            async for chunk in response.aiter_bytes(LINK_HASH_CHUNK):
                size += len(chunk)
                if expected_size is not None and size > expected_size:
                    raise _gone()
                digest.update(chunk)
                if snapshot is not None:
                    if shutil.disk_usage(state.CFG.tmp_dir).free < LINK_DISK_RESERVE + len(chunk):
                        raise _gone()
                    await audio.file_io(snapshot.write, chunk)
            if expected_size is not None and size != expected_size:
                raise _gone()
    except (OSError, TimeoutError, ValueError, httpx.HTTPError, upstream.UpstreamRefused):
        raise _gone() from None
    return digest.hexdigest(), size


async def _link_metadata(session, row, path):
    try:
        async with asyncio.timeout(LINK_METADATA_SEC):
            entry = await _entry(session, path, timeout=LINK_METADATA_SEC)
        if entry["size"] not in (None, row["size"]) or entry["mtime"] != row["mtime"]:
            raise _gone()
    except (HTTPException, TimeoutError):
        raise _gone() from None
    _require_live_link(row["id"], session)


def _drop_snapshot(key):
    if saved := LINK_SNAPSHOTS.pop(key, None):
        snapshot, _, timer = saved
        timer.cancel()
        snapshot.close()


def close_link_snapshots():
    for key in tuple(LINK_SNAPSHOTS):
        _drop_snapshot(key)


@asynccontextmanager
async def _link_snapshot(session, row, path, key, expires):
    lid, size = row["id"], row["size"]
    cached = LINK_SNAPSHOTS.pop(key, None)
    if cached:
        snapshot, _, timer = cached
        timer.cancel()
    else:
        try:
            snapshot = tempfile.TemporaryFile(dir=state.CFG.tmp_dir)
        except OSError:
            raise _gone() from None
    verified = False
    try:
        if not cached:
            try:
                digest, _ = await _link_content(session, path, snapshot, expected_size=size)
            except HTTPException:
                raise _gone() from None
            if digest != _plain(row["content_digest"]):
                raise _gone()
        _require_live_link(lid, session)
        verified = True
        yield snapshot
    finally:
        ttl = expires - clock.NOW()
        if verified and ttl > 0 and size <= LINK_CACHE_BYTES:
            while (len(LINK_SNAPSHOTS) >= LINK_CACHE_MAX or
                   size + sum(saved[1] for saved in LINK_SNAPSHOTS.values()) > LINK_CACHE_BYTES):
                _drop_snapshot(next(iter(LINK_SNAPSHOTS)))
            timer = asyncio.get_running_loop().call_later(ttl, _drop_snapshot, key)
            LINK_SNAPSHOTS[key] = (snapshot, size, timer)
        else:
            snapshot.close()


async def _verified(body, request):
    chat_shares._same_origin(request)
    _attempt(request)
    if not TOKEN_RE.fullmatch(body.token):
        raise _gone()
    row = _live("l.token_hash", security.digest(body.token))
    if row is None:
        import project_links
        row, entries = await project_links.verified(body, request)
        return row, row["name"], entries
    session, path, name = _resolve(row)
    try:
        await _link_metadata(session, row, path)
    finally:
        await session.close()
    email_accounts.refund("file_link", _ip(request))
    return row, name, row["size"]


@public.api_route("/f", methods=["GET", "HEAD"])
async def page():
    return HTMLResponse(auth.page("file.html"), headers=chat_shares.PUBLIC_HEADERS)


@public.post("/f/check")
async def check(body: TokenIn, request: Request):
    row, name, size = await _verified(body, request)
    if isinstance(size, dict):
        return JSONResponse({"name": name, "expires": row["expires"], "remaining": row["remaining"],
                             "items": [{"id": key, "name": value[0]} for key, value in size.items()]},
                            headers=chat_shares.PUBLIC_HEADERS)
    return JSONResponse({"name": name, "size": size, "expires": row["expires"]},
                        headers=chat_shares.PUBLIC_HEADERS)


@public.post("/f/open", status_code=204)
async def open_link(body: TokenIn, request: Request):
    row, _, entries = await _verified(body, request)
    ticket = [COOKIE, row["id"], clock.NOW()]
    if isinstance(entries, dict):
        if body.item not in entries:
            raise _gone()
        ticket.extend((body.item, security.digest(request.cookies[auth.COOKIE]) if row["audience"] != "public" else None))
    opened = security.encrypt(json.dumps(ticket)).decode("ascii")
    log.info("ссылка на файл %s открыта", row["id"][:8])
    response = Response(status_code=204, headers=chat_shares.PUBLIC_HEADERS)
    response.set_cookie(COOKIE, opened, max_age=OPEN_SEC, path="/f/file", secure=True, httponly=True,
                        samesite="strict")
    return response


@public.get("/f/file")
async def link_file(request: Request):
    opened = request.cookies.get(COOKIE, "")
    try:
        if not opened or len(opened) > 512:
            raise ValueError
        scope, lid, issued, *selection = json.loads(security.decrypt(opened.encode("ascii")))
        if scope != COOKIE or not ID_RE.fullmatch(lid) or not 0 <= clock.NOW() - issued < OPEN_SEC:
            raise ValueError
    except (InvalidToken, TypeError, ValueError):
        raise _gone() from None
    if selection:
        import project_links
        return await project_links.download(request, lid, selection[0], selection[1] if len(selection) == 2 else None)
    row = _live("l.id", lid)
    session, path, name = _resolve(row)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(session.close)
        await _link_metadata(session, row, path)
        size = row["size"]
        value = request.headers.get("range", "")
        span = media.byte_range(value, size) if value else None
        headers = {**chat_shares.PUBLIC_HEADERS, "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff",
                   "Content-Disposition": media.disposition(name), "Content-Security-Policy": "default-src 'none'; sandbox"}
        if span == media.UNSATISFIABLE or (value and span is None):
            return Response(status_code=416, headers=headers | {"Content-Range": f"bytes */{size}"})
        start, end = span if span else (0, size - 1)
        length = end - start + 1
        headers["Content-Length"] = str(length)
        if span:
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        await stack.enter_async_context(_link_slot(lid, _ip(request)))
        expires = min(row["expires"], issued + OPEN_SEC)
        snapshot = await stack.enter_async_context(_link_snapshot(session, row, path, security.digest(opened), expires))

        async def chunks():
            await audio.file_io(snapshot.seek, start)
            remaining = length
            while remaining:
                chunk = await audio.file_io(snapshot.read, min(media.CHUNK, remaining))
                _require_live_link(lid, session)
                if not chunk:
                    raise OSError("file snapshot ended early")
                remaining -= len(chunk)
                yield chunk

        return mcp_sections.ArtifactStream(stack.pop_all(), chunks(), media_type="application/octet-stream",
                                           status_code=206 if span else 200, headers=headers)
