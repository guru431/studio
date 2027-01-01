"""Personal Yandex Disk WebDAV connections and file export from Media."""
import asyncio
import secrets
import shutil
import tempfile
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


member = core.disk_require_member
account_rows = core.disk_user_accounts
account_row = core.disk_user_account
credentials = core.disk_user_credentials
accounts = core.disk_list_accounts


async def read_model(request, model, limit=8192):
    return await execute(core.disk_read_model(request, model, limit))


@router.get(SETTINGS)
async def get_settings(request: Request):
    return core.disk_account_settings(request, False)


@router.put(SETTINGS)
async def save_settings(request: Request):
    return await save_account(request, None, add=False)


@router.post(SETTINGS, status_code=201)
async def add_settings(request: Request):
    return await save_account(request, None, add=True)


@router.put(SETTINGS + "/{account_id}")
async def update_settings(account_id: int, request: Request):
    return await save_account(request, account_id, add=False)


require_account = core.disk_require_account


async def save_account(request, account_id, *, add):
    return await execute(core.disk_save_account(request, account_id, add, security.encrypt))


@router.delete(SETTINGS, status_code=204)
async def remove_settings(request: Request):
    core.disk_remove_first(request)


@router.delete(SETTINGS + "/{account_id}", status_code=204)
async def remove_settings_account(account_id: int, request: Request):
    remove_account(member(request), account_id)


remove_account = core.disk_delete_account


@router.post(SETTINGS + "/{account_id}/check", status_code=204)
async def check_settings_account(account_id: int, request: Request):
    await execute(core.disk_check_account(request, account_id))


@router.get(MEDIA)
async def media_config(request: Request):
    return core.disk_account_settings(request, True)


path_parts = core.disk_path_parts
child_path = core.disk_child_path
url_path = core.disk_url_path


def connection_id(blob):
    return core.sha256_hex(blob)


connection_changed = core.disk_changed
account_auth = core.disk_authorize_account
selected_connection = core.disk_selected_connection
check_connection = core.disk_check_connection
check_status = core.disk_require_status


async def dav(authn, method, path, *, wait=45, xml=False, headers=None, **kwargs):
    return await execute(core.disk_webdav(authn, method, path, wait, xml, headers, kwargs))


async def properties(authn, parts, *, depth=0, folder=False):
    return await execute(core.disk_read_properties(authn, parts, depth, folder))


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
    return await execute(core.disk_action_input(request))


@router.post(MEDIA + "/library/list")
async def export_list(request: Request):
    return await execute(core.disk_selection_input(request))


async def _archive_plan(request, row, authn, parent, items):
    """Обходим дерево до выдачи ссылки. В ZIP попадут только перечисленные здесь пути."""
    return await execute(core.disk_prepare_tree(request, row, authn, parent, items))


async def _timed_archive_plan(request, row, authn, parent, items):
    return await execute(core.disk_prepare_tree_timed(request, row, authn, parent, items))


@router.post(MEDIA + "/downloads")
async def prepare_download(request: Request):
    return await execute(core.disk_download_input(request))


def disk_bytes(request, row, authn, parts):
    return native_stream(core.disk_get_bytes(request, row, authn, parts))


def disk_archive(request, row, authn, items):
    return native_stream(core.disk_zip_stream(request, row, authn, items, ARCHIVE_BYTES))


_download = core.disk_load_download


@router.get(MEDIA + "/downloads/{token}/status")
async def download_status(token: str, request: Request):
    return core.disk_load_status(request, token)


@router.get(MEDIA + "/downloads/{token}")
async def download(token: str, request: Request):
    return await execute(core.disk_download_response(request, token))


@router.post(MEDIA + "/public-link")
async def public_link(request: Request):
    return await execute(core.disk_link_input(request))


@router.post(MEDIA + "/folders")
async def create_folder(request: Request):
    return await execute(core.disk_folder_input(request))


@router.patch(MEDIA + "/folders", status_code=204)
async def rename_folder(request: Request):
    return await execute(core.disk_rename_input(request))


async def stage(request, stream):
    return await execute(core.disk_stage_body(request, stream))


def chunks(stream, request, progress):
    return native_stream(core.disk_upload_chunks(stream, request, progress))


upload_slot = core.DiskUploadSlot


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
