"""Personal Yandex Disk WebDAV connections and file export from Media."""
import asyncio
import async_file
import secrets
import shutil
import tempfile
from contextlib import aclosing, contextmanager
from typing import Literal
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
from studio_native import core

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
PROPERTIES = b'<propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>'
LIST_PROPERTIES = (b'<propfind xmlns="DAV:"><prop><resourcetype/><getlastmodified/><getcontentlength/>'
                   b'</prop></propfind>')
PUBLIC_URL = "{urn:yandex:disk:meta}public_url"
PUBLISH = (b'<propertyupdate xmlns="DAV:"><set><prop><public_url xmlns="urn:yandex:disk:meta">true</public_url>'
           b'</prop></set></propertyupdate>')
PUBLIC_HOSTS = {"disk.yandex.ru", "disk.yandex.com", "yadi.sk"}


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


Download = core.DiskDownload


class DAVTree(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("Unexpected document type")


def fail(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


def member(request):
    return core.disk_member(request, access.in_system_group, HTTPException)


def account_rows(uid):
    return core.disk_account_rows(state.DB, uid)


def account_row(uid, account_id):
    return core.disk_account_row(state.DB, uid, account_id, None)


def credentials(blob):
    return core.disk_credentials(blob, security.decrypt, Credentials.model_validate_json, InvalidToken)


def accounts(uid, *, media=False):
    return core.disk_accounts(account_rows(uid), credentials, connection_id, media)


async def read_model(request, model, limit=8192):
    member(request)
    raw = await forms.read_body(request, limit)
    auth.recheck(request)
    member(request)
    # Neither the password nor a path can appear in a validation response.
    return core.disk_validate_payload(model, raw, ValidationError, HTTPException)


@router.get(SETTINGS)
async def get_settings(request: Request):
    return core.disk_settings(accounts(member(request)), None)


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
    return core.disk_account_row(state.DB, uid, account_id, HTTPException)


async def save_account(request, account_id, *, add):
    saved = await read_model(request, Credentials)
    uid, previous = core.disk_account_start(
        request, saved, account_id, add, (member, require_account, account_rows), HTTPException)
    await verify_root(httpx.BasicAuth(saved.login, saved.password))
    with sections.transaction(immediate=True):
        return core.disk_account_finish(
            state.DB, uid, request, previous, saved, add, (check_connection, auth.recheck, member),
            (account_rows, connection_changed), (accounts, credentials, security.encrypt), HTTPException)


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
    core.disk_remove_account(state.DB, uid, account_id, HTTPException)


@router.post(SETTINGS + "/{account_id}/check", status_code=204)
async def check_settings_account(account_id: int, request: Request):
    row = require_account(member(request), account_id)
    await verify_root(account_auth(row))
    check_connection(request, row)


@router.get(MEDIA)
async def media_config(request: Request):
    return core.disk_settings(accounts(member(request), media=True), UPLOAD_MAX)


def path_parts(path, *, empty=True):
    return core.disk_path(None, path, empty, PATH_MAX, HTTPException)


def child_path(parent, name):
    return core.disk_path(parent, name, False, PATH_MAX, HTTPException)


def url_path(parts, *, folder=False):
    return core.disk_url(parts, folder)


def connection_id(blob):
    return core.sha256_hex(blob)


def connection_changed():
    fail(409, "yandex_disk_changed", "Подключение Яндекс Диска изменилось. Обновите список папок")


def account_auth(row):
    return core.disk_account_auth(row, credentials, httpx.BasicAuth, HTTPException)


def selected_connection(request):
    return core.disk_select(account_rows(member(request)), request.headers.get("x-studio-disk-connection"),
                            account_auth, connection_changed, fail)


def check_connection(request, row):
    core.disk_validate_connection(request, row, auth.recheck, lock_policy.stream_live, member, account_row,
                                  connection_changed)


def check_status(status, expected):
    core.disk_check_status(status, expected, HTTPException)


async def dav(authn, method, path, *, wait=45, xml=False, headers=None, **kwargs):
    headers = {"Accept-Encoding": "identity", **(headers or {})}
    try:
        async with asyncio.timeout(wait), state.HTTP.stream(method, ORIGIN + path, auth=authn, headers=headers,
                                                           follow_redirects=False, **kwargs) as response:
            if xml and response.status_code == 207:
                data = core.BoundedBody(XML_MAX)
                async for chunk in response.aiter_bytes():
                    if not data.append(chunk):
                        fail(502, "yandex_disk_listing", "Список папок на Яндекс Диске слишком большой")
                return response.status_code, core.disk_multistatus(data.take(), ElementTree, DAVTree, HTTPException)
            return response.status_code, None
    except (TimeoutError, httpx.TimeoutException):
        fail(504, "yandex_disk_timeout", "Яндекс Диск не ответил вовремя")
    except httpx.HTTPError:
        fail(502, "yandex_disk_upstream", "Яндекс Диск не выполнил запрос")


async def properties(authn, parts, *, depth=0, folder=False):
    path, content, headers = core.disk_resource_properties(parts, folder, depth, LIST_PROPERTIES, PROPERTIES)
    return await dav(authn, "PROPFIND", path, xml=True, content=content, headers=headers)


def collections(tree):
    return core.disk_collections(tree)


async def verify_root(authn):
    status, tree = await properties(authn, (), folder=True)
    if error := core.disk_root_error(status, tree):
        fail(*error)


@router.post(MEDIA + "/folders/list")
async def list_folders(request: Request):
    body = await read_model(request, Folder)
    parent = path_parts(body.path)
    row, authn = selected_connection(request)
    return await listing(request, row, authn, parent)


async def listing(request, row, authn, parent):
    status, tree = await properties(authn, parent, depth=1, folder=True)
    check_connection(request, row)
    return core.disk_listing(status, tree, parent, HTTPException)


@router.post(MEDIA + "/operation", status_code=204)
async def item_action(request: Request):
    body = await read_model(request, DiskAction)
    parts = path_parts(body.path, empty=False)
    row, authn = selected_connection(request)
    headers = core.disk_transfer_headers(body, parts, path_parts, child_path, fail)
    status, tree = await properties(authn, parts, folder=body.folder)
    core.disk_assert_item(status, tree, parts, body.folder, HTTPException)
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
    items = core.disk_export_selection(entries, body.ids, media_library, HTTPException)
    check_connection(request, row)
    return {"items": items}


async def _archive_plan(request, row, authn, parent, items):
    """Обходим дерево до выдачи ссылки. В ZIP попадут только перечисленные здесь пути."""
    children = []
    if core.disk_archive_listing(items):
        children = (await listing(request, row, authn, parent))["items"]
    plan = core.DiskArchive(items, children, len(parent), ARCHIVE_ITEMS, ARCHIVE_DEPTH, ARCHIVE_BYTES, PATH_MAX)
    children = []
    while True:
        try:
            parts = plan.next_folder(children)
        except ValueError as exc:
            fail(*core.disk_archive_error(exc, False))
        if parts is None:
            return plan.plan
        children = (await listing(request, row, authn, parts))["items"]


@router.post(MEDIA + "/downloads")
async def prepare_download(request: Request):
    body = await read_model(request, Downloads, 64 * 1024)
    row, authn = selected_connection(request)
    parent = path_parts(body.path)
    try:
        items = core.disk_selection(parent, body.items, PATH_MAX)
    except ValueError as exc:
        fail(*core.disk_archive_error(exc, True))
    if core.disk_archive_needed(items):
        try:
            async with asyncio.timeout(120):
                items = await _archive_plan(request, row, authn, parent, items)
        except TimeoutError:
            fail(504, "yandex_disk_timeout", "Подготовка архива заняла слишком много времени")
        check_connection(request, row)
    uid, now = member(request), clock.NOW()
    token = secrets.token_urlsafe(18)
    held = Download(now, uid, row["id"], connection_id(row["secret_enc"]), items)
    core.disk_issue(DOWNLOADS, token, held, media.ARCHIVE_TTL_SEC, media.ARCHIVE_KEEP)
    return {"id": token}


async def disk_bytes(request, row, authn, parts):
    check_connection(request, row)
    async with state.HTTP.stream("GET", ORIGIN + url_path(parts), auth=authn, follow_redirects=False,
                                 headers={"Accept-Encoding": "identity"}) as response:
        check_status(response.status_code, (200,))
        async for chunk in response.aiter_bytes(CHUNK):
            check_connection(request, row)
            yield chunk


async def disk_archive(request, row, authn, items):
    archive = core.DiskZip(ARCHIVE_BYTES)
    try:
        for parts, folder, name in core.disk_archive_names(items):
            if folder:
                check_connection(request, row)
                yield archive.folder(name, core.zip_time(clock.NOW(), None))
                continue
            async with aclosing(disk_bytes(request, row, authn, parts)) as source:
                archive.begin(name)
                async for chunk in source:
                    block = archive.push(chunk)
                    if block is None:
                        fail(413, "yandex_disk_size", "Общий размер файлов архива превышает 2 ГиБ")
                    yield block
            yield archive.finish()
    finally:
        directory = archive.close()
    yield directory


def _download(request, token, *, status=False):
    uid = member(request)
    return core.disk_download_source(DOWNLOADS, token, uid, clock.NOW(), media.ARCHIVE_TTL_SEC, status,
                                     (require_account, connection_changed, fail))


@router.get(MEDIA + "/downloads/{token}/status")
async def download_status(token: str, request: Request):
    held, _ = _download(request, token, status=True)
    return held.response()


@router.get(MEDIA + "/downloads/{token}")
async def download(token: str, request: Request):
    held, row = _download(request, token)
    items = held.items
    authn = account_auth(row)
    single, name = held.begin(clock.NOW())
    stream = disk_bytes(request, row, authn, items[0][0]) if single else disk_archive(request, row, authn, items)
    try:
        first = await anext(stream, b"")
    except asyncio.CancelledError:
        core.disk_download_error(held, None, True)
        raise
    except HTTPException as exc:
        core.disk_download_error(held, exc.detail, False)
        raise
    except httpx.HTTPError:
        core.disk_download_error(held, None, False)
        fail(502, "yandex_disk_upstream", held.error)

    async def content():
        try:
            yield first
            async for chunk in stream:
                held.touched = clock.NOW()
                yield chunk
            held.status = "done"
        except (HTTPException, httpx.HTTPError) as exc:
            core.disk_download_error(held, exc.detail if isinstance(exc, HTTPException) else None, False)
            raise media.StorageError("WebDAV download interrupted") from None
        finally:
            held.finish(clock.NOW())
            await stream.aclose()

    mime, headers = core.disk_download_headers(name, single)
    return StreamingResponse(content(), media_type=mime, headers=headers)


@router.post(MEDIA + "/public-link")
async def public_link(request: Request):
    body = await read_model(request, PublishItem)
    parts = path_parts(body.path, empty=False)
    row, authn = selected_connection(request)
    status, tree = await dav(authn, "PROPPATCH", url_path(parts, folder=body.folder), xml=True,
                             content=PUBLISH, headers={"Content-Type": "application/xml"})
    check_connection(request, row)
    return core.disk_public_link(status, tree, parts, PUBLIC_URL, PUBLIC_HOSTS, HTTPException)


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
    budget = core.TransferBudget(UPLOAD_MAX, media_spool.DISK_FLOOR)
    async for chunk in request.stream():
        if not budget.accept(chunk):
            fail(413, "yandex_disk_size", "Файл слишком большой для загрузки на Яндекс Диск")
        if chunk:
            if not budget.fits(shutil.disk_usage(state.CFG.tmp_dir).free):
                fail(507, "yandex_disk_storage", "На сервере Studio недостаточно места для загрузки")
            await asyncio.to_thread(stream.write, chunk)
    stream.seek(0)
    return budget.size


async def chunks(stream, request, progress):
    while data := await async_file.file_io(stream.read, CHUNK):
        if not lock_policy.stream_live(request.state.digest, request.state.user.id, {"media"}):
            fail(423, "locked", "Раздел заблокирован")
        if progress is not None:
            progress[0] += len(data)
        yield data


@contextmanager
def upload_slot(uid):
    if not core.disk_upload_slot(UPLOADS, uid):
        fail(429, "yandex_disk_busy", "Дождитесь завершения текущей выгрузки на Яндекс Диск")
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
                          headers=core.disk_put_headers(size))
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
                        yield core.disk_upload_event(0, size, None)
                        while not task.done():
                            await asyncio.wait([task], timeout=1)
                            if not task.done():
                                check_connection(request, row)
                                yield core.disk_upload_event(sent[0], size, None)
                        await task
                    finally:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
            yield core.disk_upload_event(None, size, None)
        except HTTPException as error:
            yield core.disk_upload_event(None, size, error.detail)
        except OSError:
            yield core.disk_upload_event(None, size, forms.STORAGE)

    return StreamingResponse(progress(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.put(MEDIA + "/upload", status_code=204)
async def upload(request: Request):
    row, authn = selected_connection(request)
    uid = request.state.user.id
    parts, length = core.disk_upload_fields(request.headers, PATH_MAX, UPLOAD_MAX, fail)
    try:
        state.CFG.tmp_dir.mkdir(mode=0o700, exist_ok=True)
        with upload_slot(uid), tempfile.TemporaryFile(dir=state.CFG.tmp_dir) as stream:
            size = await stage(request, stream)
            if length is not None and size != length:
                fail(422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
            await check_destination(request, row, authn, parts)
            await put_stream(request, row, authn, parts, stream, size)
    except OSError:
        fail(507, "yandex_disk_storage", "На сервере Studio недостаточно места для загрузки")
