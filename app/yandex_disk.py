"""Personal Yandex Disk WebDAV connections and file export from Media."""
import asyncio
import secrets
import shutil
import tempfile
from contextlib import contextmanager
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
import security
import state
from studio_native import core, execute, stream as native_stream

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
    return await execute(core.disk_read_model(request, model, limit))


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
    return await execute(core.disk_save_account(request, account_id, add, security.encrypt))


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
    await execute(core.disk_check_account(request, account_id))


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
    return await execute(core.disk_webdav(authn, method, path, wait, xml, headers, kwargs))


async def properties(authn, parts, *, depth=0, folder=False):
    path, content, headers = core.disk_resource_properties(parts, folder, depth, LIST_PROPERTIES, PROPERTIES)
    return await dav(authn, "PROPFIND", path, xml=True, content=content, headers=headers)


collections = core.disk_collections


async def verify_root(authn):
    await execute(core.disk_verify_root(authn))


@router.post(MEDIA + "/folders/list")
async def list_folders(request: Request):
    return await execute(core.disk_read_folder(request, None))


async def listing(request, row, authn, parent):
    return await execute(core.disk_read_folder(request, (row, authn, parent)))


@router.post(MEDIA + "/operation", status_code=204)
async def item_action(request: Request):
    body = await read_model(request, DiskAction)
    return await execute(core.disk_do_action(request, body))


@router.post(MEDIA + "/library/list")
async def export_list(request: Request):
    body = await read_model(request, MediaSelection)
    return await execute(core.disk_list_media(request, body))


async def _archive_plan(request, row, authn, parent, items):
    """Обходим дерево до выдачи ссылки. В ZIP попадут только перечисленные здесь пути."""
    limits = ARCHIVE_ITEMS, ARCHIVE_DEPTH, ARCHIVE_BYTES, PATH_MAX
    return await execute(core.disk_archive_plan((request, row, authn), parent, items, limits, listing, fail))


async def _timed_archive_plan(request, row, authn, parent, items):
    try:
        async with asyncio.timeout(120):
            return await _archive_plan(request, row, authn, parent, items)
    except TimeoutError:
        fail(504, "yandex_disk_timeout", "Подготовка архива заняла слишком много времени")


@router.post(MEDIA + "/downloads")
async def prepare_download(request: Request):
    body = await read_model(request, Downloads, 64 * 1024)
    return await execute(core.disk_issue_download(request, body))


def disk_bytes(request, row, authn, parts):
    return native_stream(core.disk_get_bytes(request, row, authn, parts))


def disk_archive(request, row, authn, items):
    return native_stream(core.disk_zip_stream(request, row, authn, items, ARCHIVE_BYTES))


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
    return await execute(core.disk_download_response(request, token))


@router.post(MEDIA + "/public-link")
async def public_link(request: Request):
    body = await read_model(request, PublishItem)
    return await execute(core.disk_publish_item(request, body))


@router.post(MEDIA + "/folders")
async def create_folder(request: Request):
    body = await read_model(request, NewFolder)
    return await execute(core.disk_add_folder(request, body))


@router.patch(MEDIA + "/folders", status_code=204)
async def rename_folder(request: Request):
    body = await read_model(request, RenameFolder)
    return await execute(core.disk_rename_folder(request, body))


async def stage(request, stream):
    limits = UPLOAD_MAX, media_spool.DISK_FLOOR
    return await execute(core.disk_stage(aiter(request.stream()), stream, limits, state.CFG.tmp_dir, shutil.disk_usage, fail))


def chunks(stream, request, progress):
    return native_stream(core.disk_upload_chunks(stream, request, progress))


@contextmanager
def upload_slot(uid):
    core.disk_begin_upload(UPLOADS, uid, fail)
    try:
        yield
    finally:
        UPLOADS.discard(uid)


async def check_destination(request, row, authn, parts):
    await execute(core.disk_check_destination(request, row, authn, parts))


async def put_stream(request, row, authn, parts, stream, size, *, wait=UPLOAD_SEC, progress=None):
    await execute(core.disk_put((request, row, authn), parts, stream, size, wait, progress))


@router.post(MEDIA + "/upload/media")
async def export_file(request: Request):
    progress = await execute(core.disk_export_media(request))
    return StreamingResponse(progress, media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.put(MEDIA + "/upload", status_code=204)
async def upload(request: Request):
    await execute(core.disk_receive_upload(request))
