"""Personal Yandex Disk WebDAV connections and file export from Media."""
import asyncio
import hashlib
import json
import re
import shutil
import tempfile
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import access
import auth
import db
import forms
import media_spool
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
UPLOADS: set[int] = set()
DAV = {"d": "DAV:"}
PROPERTIES = b'<propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>'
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


class RenameFolder(Folder):
    name: str = Field(max_length=255)


class DAVTree(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("Unexpected document type")


def fail(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


def member(request):
    uid = request.state.user.id
    if not access.in_group(uid, db.YANDEX_DISK_GROUP):
        fail(403, "yandex_disk_group", "Выгрузка доступна участникам группы «Яндекс диск»")
    return uid


def stored(uid):
    row = state.DB.execute("SELECT secret_enc FROM yandex_disk_accounts WHERE user_id = ?", (uid,)).fetchone()
    return row[0] if row else None


def credentials(blob):
    if blob:
        try:
            return Credentials.model_validate_json(security.decrypt(blob))
        except (InvalidToken, ValueError):
            pass
    return None


def settings(blob):
    saved = credentials(blob)
    return {"login": saved.login if saved else "", "configured": saved is not None}


async def read_model(request, model):
    member(request)
    raw = await forms.read_body(request, 8192)
    member(request)
    try:
        return model.model_validate_json(raw)
    except ValidationError:
        # Neither the password nor a path can appear in a validation response.
        fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")


@router.get(SETTINGS)
async def get_settings(request: Request):
    return settings(stored(member(request)))


@router.put(SETTINGS)
async def save_settings(request: Request):
    saved = await read_model(request, Credentials)
    saved.login = saved.login.strip()
    if (not saved.login or ":" in saved.login or any(c.isspace() for c in saved.login)
            or BAD_NAME.search(saved.login) or not saved.password.strip() or BAD_NAME.search(saved.password)):
        fail(422, "yandex_disk_input", "Проверьте логин и пароль приложения Яндекс Диска")
    state.DB.execute("INSERT INTO yandex_disk_accounts(user_id, secret_enc) VALUES (?, ?)"
                     " ON CONFLICT(user_id) DO UPDATE SET secret_enc = excluded.secret_enc",
                     (member(request), security.encrypt(saved.model_dump_json())))
    return {"login": saved.login, "configured": True}


@router.delete(SETTINGS, status_code=204)
async def remove_settings(request: Request):
    state.DB.execute("DELETE FROM yandex_disk_accounts WHERE user_id = ?", (member(request),))


@router.get(MEDIA)
async def media_config(request: Request):
    blob = stored(member(request))
    configured = credentials(blob) is not None
    return {"configured": configured, "connection": connection_id(blob) if configured else "", "upload_max": UPLOAD_MAX}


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


def selected_connection(request):
    blob = stored(member(request))
    saved = credentials(blob)
    if saved is None:
        fail(409, "yandex_disk_settings", "Укажите логин и пароль приложения в настройках учётки")
    if request.headers.get("x-studio-disk-connection") != connection_id(blob):
        connection_changed()
    return blob, httpx.BasicAuth(saved.login, saved.password)


def check_connection(request, blob):
    auth.recheck(request)
    if stored(member(request)) != blob:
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
    return await dav(authn, "PROPFIND", url_path(parts, folder=folder), xml=True, content=PROPERTIES,
                     headers={"Depth": str(depth), "Content-Type": "application/xml"})


def collections(tree):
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
        if all(map(valid_name, parts)) and any(
                p.findtext("d:status", "", DAV).split()[1:2] == ["200"]
                and p.find("d:prop/d:resourcetype/d:collection", DAV) is not None
                for p in item.findall("d:propstat", DAV)):
            yield parts


@router.post(MEDIA + "/folders/list")
async def list_folders(request: Request):
    body = await read_model(request, Folder)
    parent = path_parts(body.path)
    blob, authn = selected_connection(request)
    status, tree = await properties(authn, parent, depth=1, folder=True)
    check_connection(request, blob)
    check_status(status, (207,))
    paths = set(collections(tree))
    if parent not in paths:
        fail(404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    return {"folders": sorted({p[-1] for p in paths if len(p) == len(parent) + 1 and p[:-1] == parent}, key=str.casefold)}


@router.post(MEDIA + "/folders", status_code=204)
async def create_folder(request: Request):
    body = await read_model(request, NewFolder)
    parts = child_path(path_parts(body.path), body.name)
    blob, authn = selected_connection(request)
    status, _ = await dav(authn, "MKCOL", url_path(parts, folder=True))
    if status in (405, 409, 412) and body.existing:
        check_connection(request, blob)
        found, tree = await properties(authn, parts, folder=True)
        if found == 207 and parts in collections(tree):
            return
    check_status(status, (201,))


@router.patch(MEDIA + "/folders", status_code=204)
async def rename_folder(request: Request):
    body = await read_model(request, RenameFolder)
    parts = path_parts(body.path, empty=False)
    target = child_path(parts[:-1], body.name)
    blob, authn = selected_connection(request)
    status, tree = await properties(authn, parts, folder=True)
    check_status(status, (207,))
    if parts not in collections(tree):
        fail(404, "yandex_disk_missing", "Папка на Яндекс Диске не найдена")
    if parts == target:
        return
    check_connection(request, blob)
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


async def chunks(stream):
    while data := await asyncio.to_thread(stream.read, CHUNK):
        yield data


@router.put(MEDIA + "/upload", status_code=204)
async def upload(request: Request):
    blob, authn = selected_connection(request)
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
    if uid in UPLOADS or len(UPLOADS) >= 2:
        fail(429, "yandex_disk_busy", "Дождитесь завершения текущей выгрузки на Яндекс Диск")
    UPLOADS.add(uid)
    try:
        state.CFG.tmp_dir.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryFile(dir=state.CFG.tmp_dir) as stream:
            size = await stage(request, stream)
            if length is not None and size != int(length):
                fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
            check_connection(request, blob)
            status, _ = await properties(authn, parts)
            check_status(412 if status == 207 else status, (404,))
            check_connection(request, blob)
            status, _ = await dav(authn, "PUT", url_path(parts), wait=UPLOAD_SEC, content=chunks(stream) if size else b"",
                                  headers={"Content-Length": str(size), "Content-Type": "application/octet-stream",
                                           "If-None-Match": "*"})
            check_status(status, (201, 204))
    except OSError:
        fail(507, "yandex_disk_storage", "На сервере Studio недостаточно места для загрузки")
    finally:
        UPLOADS.discard(uid)
