"""Personal Yandex Disk WebDAV connections and file export from Media."""
import asyncio
import async_file
import hashlib
import json
import re
import secrets
import shutil
import tempfile
import zipfile
from contextlib import aclosing, contextmanager
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import access
import auth
import lock_policy
import clock
import db
import forms
import media
import media_library
import media_spool
import sections
import security
import state

router = APIRouter()
SETTINGS = "/api/me/yandex-disk"
MEDIA = "/api/media-workbench/yandex-disk"
ORIGIN = "https://webdav.yandex.ru"
UPLOAD_MAX = media_spool.UPLOAD_MAX
UPLOAD_SEC = 600
XML_MAX = 8 * 1024 * 1024
PATH_MAX = 1200  # UTF-8 bytes before URL encoding
CHUNK = 1024 * 1024
ARCHIVE_BYTES = 2 << 30
ARCHIVE_ITEMS = 10_000
ARCHIVE_DEPTH = 64
UPLOADS: set[int] = set()
DOWNLOADS = {}
DAV = {"d": "DAV:"}
PROPERTIES = b'<propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>'
LIST_PROPERTIES = (b'<propfind xmlns="DAV:"><prop><resourcetype/><getlastmodified/><getcontentlength/>'
                   b'</prop></propfind>')
PUBLIC_URL = "{urn:yandex:disk:meta}public_url"
PUBLISH = (b'<propertyupdate xmlns="DAV:"><set><prop><public_url xmlns="urn:yandex:disk:meta">true</public_url>'
           b'</prop></set></propertyupdate>')
PUBLIC_HOSTS = {"disk.yandex.ru", "disk.yandex.com", "yadi.sk"}
BAD_NAME = re.compile(r'[\x00-\x1f\x7f\\\ud800-\udfff]')


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    login: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class Folder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(max_length=PATH_MAX)


class NewFolder(Folder):
    name: str = Field(max_length=255)
    existing: bool = False  # reuse an existing directory when copying a local tree
    report: bool = False


class RenameFolder(Folder):
    name: str = Field(max_length=255)


class PublishItem(Folder):
    folder: bool


class DiskAction(PublishItem):
    action: Literal["move", "copy", "delete"]
    destination: str = Field("", max_length=PATH_MAX)


class MediaSelection(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=100)


class MediaFile(Folder):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Downloads(Folder):
    items: list[PublishItem] = Field(min_length=1, max_length=100)


@dataclass
class Download:
    created: float
    uid: int
    account: int
    connection: str
    items: list
    status: str = "ready"
    error: str = ""
    touched: float | None = None

    def expired(self, now, *, status=False):
        since = self.touched if status and self.touched is not None else self.created
        return now - since > media.ARCHIVE_TTL_SEC


class DAVTree(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("Unexpected document type")


def fail(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


def member(request):
    uid = request.state.user.id
    if not access.in_system_group(uid, "yandex_disk"):
        fail(403, "yandex_disk_group", "Выгрузка доступна участникам группы «Яндекс диск»")
    return uid


def account_rows(uid):
    return state.DB.execute("SELECT id, secret_enc FROM yandex_disk_connections WHERE user_id = ? ORDER BY id",
                            (uid,)).fetchall()


def account_row(uid, account_id):
    return state.DB.execute("SELECT id, secret_enc FROM yandex_disk_connections WHERE user_id = ? AND id = ?",
                            (uid, account_id)).fetchone()


def credentials(blob):
    if blob:
        try:
            return Credentials.model_validate_json(security.decrypt(blob))
        except (InvalidToken, ValueError):
            pass
    return None


def accounts(uid, *, media=False):
    result = []
    for row in account_rows(uid):
        saved = credentials(row["secret_enc"])
        if saved is not None:
            item = {"id": row["id"], "login": saved.login}
            if media:
                item["connection"] = connection_id(row["secret_enc"])
            result.append(item)
    return result


async def read_model(request, model, limit=8192):
    member(request)
    raw = await forms.read_body(request, limit)
    auth.recheck(request)
    member(request)
    try:
        return model.model_validate_json(raw)
    except ValidationError:
        # Neither the password nor a path can appear in a validation response.
        fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")


@router.get(SETTINGS)
async def get_settings(request: Request):
    items = accounts(member(request))
    return {"login": items[0]["login"] if items else "", "configured": bool(items), "accounts": items}


@router.put(SETTINGS)
async def save_settings(request: Request):
    return await save_account(request, None, add=False)


@router.post(SETTINGS, status_code=201)
async def add_settings(request: Request):
    return await save_account(request, None, add=True)


@router.put(SETTINGS + "/{account_id}")
async def update_settings(account_id: int, request: Request):
    return await save_account(request, account_id, add=False)


def require_account(uid, account_id):
    row = account_row(uid, account_id)
    if row is None:
        fail(404, "yandex_disk_account_missing", "Аккаунт Яндекс Диска не найден")
    return row


async def save_account(request, account_id, *, add):
    saved = await read_model(request, Credentials)
    saved.login = saved.login.strip()
    if (not saved.login or ":" in saved.login or any(c.isspace() for c in saved.login)
            or BAD_NAME.search(saved.login) or not saved.password.strip() or BAD_NAME.search(saved.password)):
        fail(422, "yandex_disk_input", "Проверьте логин и пароль приложения Яндекс Диска")
    uid = member(request)
    if account_id is not None:
        previous = require_account(uid, account_id)
    else:
        previous = None if add else next(iter(account_rows(uid)), None)
    await verify_root(httpx.BasicAuth(saved.login, saved.password))
    with sections.transaction(immediate=True):
        if previous is not None:
            check_connection(request, previous)
            account_id = previous["id"]
        else:
            auth.recheck(request)
            member(request)
            if not add and account_rows(uid):
                connection_changed()
        if any(item["id"] != account_id and item["login"].casefold() == saved.login.casefold() for item in accounts(uid)):
            fail(409, "yandex_disk_duplicate", "Аккаунт с таким логином уже добавлен")
        if previous is None or credentials(previous["secret_enc"]) != saved:
            encrypted = security.encrypt(saved.model_dump_json())
            if previous is None:
                account_id = state.DB.execute("INSERT INTO yandex_disk_connections(user_id, secret_enc) VALUES (?, ?)",
                                              (uid, encrypted)).lastrowid
            else:
                state.DB.execute("UPDATE yandex_disk_connections SET secret_enc = ? WHERE user_id = ? AND id = ?",
                                 (encrypted, uid, account_id))
    return {"id": account_id, "login": saved.login, "configured": True}


@router.delete(SETTINGS, status_code=204)
async def remove_settings(request: Request):
    uid = member(request)
    first = next(iter(account_rows(uid)), None)
    if first is not None:
        remove_account(uid, first["id"])


@router.delete(SETTINGS + "/{account_id}", status_code=204)
async def remove_settings_account(account_id: int, request: Request):
    remove_account(member(request), account_id)


def remove_account(uid, account_id):
    deleted = state.DB.execute("DELETE FROM yandex_disk_connections WHERE user_id = ? AND id = ?",
                               (uid, account_id))
    if not deleted.rowcount:
        fail(404, "yandex_disk_account_missing", "Аккаунт Яндекс Диска не найден")


@router.post(SETTINGS + "/{account_id}/check", status_code=204)
async def check_settings_account(account_id: int, request: Request):
    row = require_account(member(request), account_id)
    await verify_root(account_auth(row))
    check_connection(request, row)


@router.get(MEDIA)
async def media_config(request: Request):
    items = accounts(member(request), media=True)
    return {"configured": bool(items), "connection": items[0]["connection"] if items else "",
            "accounts": items, "upload_max": UPLOAD_MAX}


def valid_name(name):
    return (name and name not in (".", "..") and "/" not in name and not BAD_NAME.search(name)
            and len(name.encode("utf-8")) <= 255)


def path_parts(path, *, empty=True):
    if not path and empty:
        return ()
    parts = tuple(path.split("/"))
    if not all(map(valid_name, parts)) or len(path.encode("utf-8")) > PATH_MAX:
        fail(422, "yandex_disk_path", "Недопустимое имя или путь на Яндекс Диске")
    return parts


def child_path(parent, name):
    if not valid_name(name):
        fail(422, "yandex_disk_path", "Недопустимое имя или путь на Яндекс Диске")
    return path_parts("/".join((*parent, name)))


def url_path(parts, *, folder=False):
    return "/" + "/".join(quote(part, safe="") for part in parts) + ("/" if folder and parts else "")


def connection_id(blob):
    return hashlib.sha256(blob).hexdigest()


def connection_changed():
    fail(409, "yandex_disk_changed", "Подключение Яндекс Диска изменилось. Обновите список папок")


def account_auth(row):
    saved = credentials(row["secret_enc"])
    if saved is None:
        fail(409, "yandex_disk_settings", "Укажите логин и пароль приложения в настройках учётки")
    return httpx.BasicAuth(saved.login, saved.password)


def selected_connection(request):
    rows = account_rows(member(request))
    if not rows:
        fail(409, "yandex_disk_settings", "Укажите логин и пароль приложения в настройках учётки")
    selected = request.headers.get("x-studio-disk-connection")
    for row in rows:
        if selected == connection_id(row["secret_enc"]):
            return row, account_auth(row)
    connection_changed()


def check_connection(request, row):
    auth.recheck(request)
    if request.method == "GET" and not lock_policy.stream_live(request.state.digest, request.state.user.id, {"media"}):
        connection_changed()
    if account_row(member(request), row["id"]) != row:
        connection_changed()


def check_status(status, expected):
    if status in expected:
        return
    if status in (401, 403):
        fail(403, "yandex_disk_refused", "Яндекс Диск отказал в доступе. Проверьте пароль приложения, тариф и права на папку")
    if status == 404:
        fail(404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    if status in (405, 409, 412):
        fail(409, "yandex_disk_conflict", "Имя уже занято или папка назначения изменилась")
    if status == 413:
        fail(413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
    if status == 507:
        fail(507, "yandex_disk_quota", "На Яндекс Диске недостаточно места")
    fail(502, "yandex_disk_upstream", "Яндекс Диск не выполнил запрос")


async def dav(authn, method, path, *, wait=45, xml=False, headers=None, **kwargs):
    headers = {"Accept-Encoding": "identity", **(headers or {})}
    try:
        async with asyncio.timeout(wait), state.HTTP.stream(method, ORIGIN + path, auth=authn, headers=headers,
                                                           follow_redirects=False, **kwargs) as response:
            if xml and response.status_code == 207:
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > XML_MAX:
                        fail(502, "yandex_disk_listing", "Список папок на Яндекс Диске слишком большой")
                try:
                    tree = ElementTree.fromstring(data, parser=ElementTree.XMLParser(target=DAVTree()))
                    if tree.tag == "{DAV:}multistatus":
                        return response.status_code, tree
                except (ElementTree.ParseError, ValueError):
                    pass
                fail(502, "yandex_disk_upstream", "Яндекс Диск не выполнил запрос")
            return response.status_code, None
    except (TimeoutError, httpx.TimeoutException):
        fail(504, "yandex_disk_timeout", "Яндекс Диск не ответил вовремя")
    except httpx.HTTPError:
        fail(502, "yandex_disk_upstream", "Яндекс Диск не выполнил запрос")


async def properties(authn, parts, *, depth=0, folder=False):
    return await dav(authn, "PROPFIND", url_path(parts, folder=folder), xml=True,
                     content=LIST_PROPERTIES if depth else PROPERTIES,
                     headers={"Depth": str(depth), "Content-Type": "application/xml"})


def dav_resources(tree):
    """Use the names in DAV responses, never a returned URL as a request address."""
    for item in tree.findall("d:response", DAV):
        href = item.findtext("d:href", "", DAV).strip()
        try:
            path = urlsplit(href).path
            if not path.startswith("/"):
                continue
            parts = tuple(unquote(part, errors="strict") for part in path[1:].removesuffix("/").split("/")) if path != "/" else ()
        except ValueError:
            continue
        if not all(map(valid_name, parts)):
            continue
        props = {}
        for item_status in item.findall("d:propstat", DAV):
            status = item_status.findtext("d:status", "", DAV).split()[1:2]
            if status and re.fullmatch(r"[1-5][0-9]{2}", status[0]):
                props.update((value.tag, (int(status[0]), value)) for value in item_status.findall("d:prop/*", DAV))
        yield parts, props


def resource_type(props):
    status, value = props.get("{DAV:}resourcetype", (0, None))
    if status != 200:
        return None
    return "folder" if value.find("d:collection", DAV) is not None else "file"


def collections(tree):
    return (parts for parts, props in dav_resources(tree) if resource_type(props) == "folder")


def prop_text(props, name):
    status, value = props.get(name, (0, None))
    return (value.text or "").strip() if status == 200 else ""


async def verify_root(authn):
    status, tree = await properties(authn, (), folder=True)
    if status == 401:
        fail(403, "yandex_disk_credentials", "Яндекс не принял логин или пароль приложения WebDAV")
    if status == 403:
        fail(403, "yandex_disk_access", "Яндекс запретил доступ к Диску по WebDAV. Проверьте тариф Яндекс 360")
    check_status(status, (207,))
    if () not in collections(tree):
        fail(502, "yandex_disk_upstream", "Яндекс Диск не подтвердил доступ к корневой папке")


@router.post(MEDIA + "/folders/list")
async def list_folders(request: Request):
    body = await read_model(request, Folder)
    parent = path_parts(body.path)
    row, authn = selected_connection(request)
    return await listing(request, row, authn, parent)


async def listing(request, row, authn, parent):
    status, tree = await properties(authn, parent, depth=1, folder=True)
    check_connection(request, row)
    check_status(status, (207,))
    resources = dict(dav_resources(tree))
    if resource_type(resources.get(parent, {})) != "folder":
        fail(404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    items = []
    for parts, props in resources.items():
        kind = resource_type(props)
        if kind is None or len(parts) != len(parent) + 1 or parts[:-1] != parent:
            continue
        length = prop_text(props, "{DAV:}getcontentlength")
        items.append({"name": parts[-1], "kind": kind, "modified": prop_text(props, "{DAV:}getlastmodified"),
                      "size": int(length) if kind == "file" and re.fullmatch(r"[0-9]{1,16}", length) else None})
    items.sort(key=lambda item: (item["kind"] != "folder", item["name"].casefold()))
    return {"folders": [item["name"] for item in items if item["kind"] == "folder"], "items": items}


@router.post(MEDIA + "/operation", status_code=204)
async def item_action(request: Request):
    body = await read_model(request, DiskAction)
    parts = path_parts(body.path, empty=False)
    row, authn = selected_connection(request)
    headers = {}
    if body.action != "delete":
        target = child_path(path_parts(body.destination), parts[-1])
        if target == parts or body.folder and target[:len(parts)] == parts:
            fail(409, "yandex_disk_conflict", "Проверьте папку назначения и совпадения имён")
        headers = {"Destination": url_path(target, folder=body.folder), "Overwrite": "F"}
    status, tree = await properties(authn, parts, folder=body.folder)
    check_status(status, (207,))
    if resource_type(dict(dav_resources(tree)).get(parts, {})) != ("folder" if body.folder else "file"):
        fail(409, "yandex_disk_conflict", "Содержимое папки изменилось. Обновите список")
    check_connection(request, row)
    status, _ = await dav(authn, body.action.upper(), url_path(parts, folder=body.folder), headers=headers)
    check_status(status, (200, 201, 204))


@router.post(MEDIA + "/library/list")
async def export_list(request: Request):
    body = await read_model(request, MediaSelection)
    row, _ = selected_connection(request)
    root = media_spool.root()
    if root is None:
        fail(503, "media_worker", "Обработчик медиа на сервере недоступен")
    entries = await asyncio.to_thread(media_library.read, root, member(request))
    try:
        batch = media_library.selected(entries, body.ids)
    except (KeyError, media_library.Conflict):
        fail(404, "not_found", "Файл не найден")
    base = entries[body.ids[0]]["path"].rpartition("/")[0]
    items = [{"path": item["path"].removeprefix(base + "/" if base else ""),
              "id": key if item["size"] is not None else None, "size": item["size"]}
             for key, item in batch.items()]
    items.sort(key=lambda i: (i["path"].count("/"), i["id"] is not None, i["path"]))
    check_connection(request, row)
    return {"items": items}


def _archive_size(size):
    if size > ARCHIVE_BYTES:
        fail(413, "yandex_disk_size", "Общий размер файлов архива превышает 2 ГиБ")


async def _archive_plan(request, row, authn, parent, items):
    """Обходим дерево до выдачи ссылки. В ZIP попадут только перечисленные здесь пути."""
    sizes = {}
    if any(not folder for _, folder in items):
        listing_data = await listing(request, row, authn, parent)
        sizes = {item["name"]: item["size"] for item in listing_data["items"]}
    pending = [(parts, folder, sizes.get(parts[-1])) for parts, folder in reversed(items)]
    plan = []
    size = 0
    while pending:
        parts, folder, length = pending.pop()
        if len(plan) >= ARCHIVE_ITEMS or len(parts) - len(parent) > ARCHIVE_DEPTH:
            fail(413, "yandex_disk_size", "Слишком много файлов или уровней папок для архива")
        plan.append((parts, folder))
        if not folder:
            size += length or 0
            _archive_size(size)
            continue
        children = (await listing(request, row, authn, parts))["items"]
        if len(plan) + len(pending) + len(children) > ARCHIVE_ITEMS:
            fail(413, "yandex_disk_size", "Слишком много файлов или уровней папок для архива")
        pending.extend((child_path(parts, item["name"]), item["kind"] == "folder", item["size"])
                       for item in reversed(children))
    return plan


@router.post(MEDIA + "/downloads")
async def prepare_download(request: Request):
    body = await read_model(request, Downloads, 64 * 1024)
    row, authn = selected_connection(request)
    parent = path_parts(body.path)
    items = [(child_path(parent, item.path), item.folder) for item in body.items]
    if len({parts for parts, _ in items}) != len(items):
        fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
    if len(items) > 1 or items[0][1]:
        try:
            async with asyncio.timeout(120):
                items = await _archive_plan(request, row, authn, parent, items)
        except TimeoutError:
            fail(504, "yandex_disk_timeout", "Подготовка архива заняла слишком много времени")
        check_connection(request, row)
    uid, now = member(request), clock.NOW()
    for token, held in list(DOWNLOADS.items()):
        if held.expired(now, status=True):
            del DOWNLOADS[token]
    token = secrets.token_urlsafe(18)
    DOWNLOADS[token] = Download(now, uid, row["id"], connection_id(row["secret_enc"]), items)
    for old in [key for key, held in DOWNLOADS.items() if held.uid == uid][:-media.ARCHIVE_KEEP]:
        del DOWNLOADS[old]
    return {"id": token}


class ZipBuffer:
    """Non-seekable ZIP output, drained after each chunk from WebDAV."""
    def __init__(self):
        self.data = bytearray()

    def write(self, data):
        self.data.extend(data)
        return len(data)

    def flush(self):
        pass

    def take(self):
        data = bytes(self.data)
        self.data.clear()
        return data


async def disk_bytes(request, row, authn, parts):
    check_connection(request, row)
    async with state.HTTP.stream("GET", ORIGIN + url_path(parts), auth=authn, follow_redirects=False,
                                 headers={"Accept-Encoding": "identity"}) as response:
        check_status(response.status_code, (200,))
        async for chunk in response.aiter_bytes(CHUNK):
            check_connection(request, row)
            yield chunk


async def disk_archive(request, row, authn, items):
    buffer = ZipBuffer()
    prefix = len(items[0][0]) - 1
    size = 0
    with zipfile.ZipFile(buffer, "w") as archive:
        for parts, folder in items:
            name = "/".join(parts[prefix:])
            if folder:
                check_connection(request, row)
                archive.writestr(name + "/", b"")
                yield buffer.take()
            else:
                async with aclosing(disk_bytes(request, row, authn, parts)) as source:
                    with archive.open(name, "w", force_zip64=True) as entry:
                        async for chunk in source:
                            size += len(chunk)
                            _archive_size(size)
                            entry.write(chunk)
                            yield buffer.take()
                yield buffer.take()
    yield buffer.take()


def _download(request, token, *, status=False):
    uid = member(request)
    held = DOWNLOADS.get(token)
    if not held or held.uid != uid or held.expired(clock.NOW(), status=status):
        fail(404, "not_found", "Файл не найден")
    row = require_account(uid, held.account)
    if connection_id(row["secret_enc"]) != held.connection:
        connection_changed()
    return held, row


@router.get(MEDIA + "/downloads/{token}/status")
async def download_status(token: str, request: Request):
    held, _ = _download(request, token, status=True)
    return {"state": held.status, "message": held.error}


@router.get(MEDIA + "/downloads/{token}")
async def download(token: str, request: Request):
    held, row = _download(request, token)
    items = held.items
    authn = account_auth(row)
    single = len(items) == 1 and not items[0][1]
    name = items[0][0][-1] if single else "yandex-disk.zip"
    stream = disk_bytes(request, row, authn, items[0][0]) if single else disk_archive(request, row, authn, items)
    held.status, held.error = "streaming", ""
    held.touched = clock.NOW()
    try:
        first = await anext(stream, b"")
    except asyncio.CancelledError:
        held.status, held.error = "error", "Скачивание прервано"
        raise
    except HTTPException as exc:
        held.status, held.error = "error", exc.detail["message"]
        raise
    except httpx.HTTPError:
        held.status, held.error = "error", "Яндекс Диск не выполнил запрос"
        fail(502, "yandex_disk_upstream", held.error)

    async def content():
        try:
            yield first
            async for chunk in stream:
                held.touched = clock.NOW()
                yield chunk
            held.status = "done"
        except (HTTPException, httpx.HTTPError) as exc:
            held.status = "error"
            held.error = exc.detail["message"] if isinstance(exc, HTTPException) else "Яндекс Диск не выполнил запрос"
            raise media.StorageError("WebDAV download interrupted") from None
        finally:
            held.touched = clock.NOW()
            if held.status == "streaming":
                held.status, held.error = "error", "Скачивание прервано"
            await stream.aclose()

    return StreamingResponse(content(), media_type="application/octet-stream" if single else "application/zip",
                             headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                                      "Content-Disposition": media.disposition(name)})


@router.post(MEDIA + "/public-link")
async def public_link(request: Request):
    body = await read_model(request, PublishItem)
    parts = path_parts(body.path, empty=False)
    row, authn = selected_connection(request)
    status, tree = await dav(authn, "PROPPATCH", url_path(parts, folder=body.folder), xml=True,
                             content=PUBLISH, headers={"Content-Type": "application/xml"})
    check_connection(request, row)
    check_status(status, (207,))
    props = dict(dav_resources(tree)).get(parts, {})
    check_status(props.get(PUBLIC_URL, (0, None))[0], (200,))
    try:
        link = urlsplit(prop_text(props, PUBLIC_URL))
    except ValueError:
        link = None
    if (link is None or link.scheme not in {"http", "https"} or link.netloc.lower() not in PUBLIC_HOSTS
            or not re.fullmatch(r"/(?:d|i)/[^/\s]+/?", link.path)):
        fail(502, "yandex_disk_public_link", "Яндекс Диск не вернул публичную ссылку")
    return {"url": link._replace(scheme="https").geturl()}


@router.post(MEDIA + "/folders")
async def create_folder(request: Request):
    body = await read_model(request, NewFolder)
    parts = child_path(path_parts(body.path), body.name)
    row, authn = selected_connection(request)
    status, _ = await dav(authn, "MKCOL", url_path(parts, folder=True))
    if status in (405, 409, 412) and body.existing:
        check_connection(request, row)
        found, tree = await properties(authn, parts, folder=True)
        if found == 207 and parts in collections(tree):
            return {"created": False} if body.report else Response(status_code=204)
    check_status(status, (201,))
    return {"created": True} if body.report else Response(status_code=204)


@router.patch(MEDIA + "/folders", status_code=204)
async def rename_folder(request: Request):
    body = await read_model(request, RenameFolder)
    parts = path_parts(body.path, empty=False)
    target = child_path(parts[:-1], body.name)
    row, authn = selected_connection(request)
    status, tree = await properties(authn, parts, folder=True)
    check_status(status, (207,))
    if parts not in collections(tree):
        fail(404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    if parts == target:
        return
    check_connection(request, row)
    status, _ = await dav(authn, "MOVE", url_path(parts, folder=True),
                          headers={"Destination": url_path(target, folder=True), "Overwrite": "F"})
    check_status(status, (201, 204))


async def stage(request, stream):
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > UPLOAD_MAX:
            fail(413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
        if chunk:
            if shutil.disk_usage(state.CFG.tmp_dir).free < media_spool.DISK_FLOOR + len(chunk):
                fail(507, "yandex_disk_storage", "На сервере Studio недостаточно места для загрузки")
            await asyncio.to_thread(stream.write, chunk)
    stream.seek(0)
    return size


async def chunks(stream, request, progress):
    while data := await async_file.file_io(stream.read, CHUNK):
        if not lock_policy.stream_live(request.state.digest, request.state.user.id, {"media"}):
            fail(423, "locked", "Раздел заблокирован")
        if progress is not None:
            progress[0] += len(data)
        yield data


@contextmanager
def upload_slot(uid):
    if uid in UPLOADS or len(UPLOADS) >= 8:
        fail(429, "yandex_disk_busy", "Дождитесь завершения текущей выгрузки на Яндекс Диск")
    UPLOADS.add(uid)
    try:
        yield
    finally:
        UPLOADS.discard(uid)


async def check_destination(request, row, authn, parts):
    check_connection(request, row)
    status, _ = await properties(authn, parts)
    check_status(412 if status == 207 else status, (404,))


async def put_stream(request, row, authn, parts, stream, size, *, wait=UPLOAD_SEC, progress=None):
    check_connection(request, row)
    status, _ = await dav(authn, "PUT", url_path(parts), wait=wait, content=chunks(stream, request, progress) if size else b"",
                          headers={"Content-Length": str(size), "Content-Type": "application/octet-stream",
                                   "If-None-Match": "*"})
    check_status(status, (201, 204))


@router.post(MEDIA + "/upload/media")
async def export_file(request: Request):
    body = await read_model(request, MediaFile)
    row, authn = selected_connection(request)
    parts = path_parts(body.path, empty=False)
    uid = request.state.user.id
    root = media_spool.root()
    if root is None:
        fail(503, "media_worker", "Обработчик медиа на сервере недоступен")
    try:
        target, _ = await asyncio.to_thread(media_library.asset, root, uid, body.id)
        size = (await asyncio.to_thread(target.stat)).st_size
    except (KeyError, FileNotFoundError):
        fail(404, "not_found", "Файл не найден")
    except OSError:
        raise HTTPException(503, forms.STORAGE) from None
    await check_destination(request, row, authn, parts)

    async def progress():
        # A long PUT should keep the proxy alive and stop on client disconnect.
        try:
            sent = [0]
            with upload_slot(uid):
                async with async_file.reading(target) as stream:
                    task = asyncio.create_task(put_stream(request, row, authn, parts, stream, size, wait=4 * 3600, progress=sent))
                    try:
                        yield "event: progress\ndata: 0\n\n"
                        while not task.done():
                            await asyncio.wait([task], timeout=1)
                            if not task.done():
                                check_connection(request, row)
                                yield f"event: progress\ndata: {min(99, sent[0] * 100 // max(1, size))}\n\n"
                        await task
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            yield "event: done\ndata: 100\n\n"
        except HTTPException as error:
            yield f"event: error\ndata: {json.dumps(error.detail)}\n\n"
        except OSError:
            yield f"event: error\ndata: {json.dumps(forms.STORAGE)}\n\n"

    return StreamingResponse(progress(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.put(MEDIA + "/upload", status_code=204)
async def upload(request: Request):
    row, authn = selected_connection(request)
    uid = request.state.user.id
    try:
        path = unquote(request.headers.get("x-studio-filename", ""), errors="strict")
    except ValueError:
        fail(422, "yandex_disk_path", "Недопустимое имя или путь на Яндекс Диске")
    parts = path_parts(path, empty=False)
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,20}", length):
            fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
        if int(length) > UPLOAD_MAX:
            fail(413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
    try:
        state.CFG.tmp_dir.mkdir(mode=0o700, exist_ok=True)
        with upload_slot(uid), tempfile.TemporaryFile(dir=state.CFG.tmp_dir) as stream:
            size = await stage(request, stream)
            if length is not None and size != int(length):
                fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
            await check_destination(request, row, authn, parts)
            await put_stream(request, row, authn, parts, stream, size)
    except OSError:
        fail(507, "yandex_disk_storage", "На сервере Studio недостаточно места для загрузки")
