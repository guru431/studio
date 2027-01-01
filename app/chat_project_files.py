"""Project folders and files, stored in Studio media. Files from chat history follow their chat."""
import asyncio
import logging
import sqlite3
import unicodedata
from typing import Any
import uuid
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import iterate_in_threadpool

import auth
import chat_projects
import clock
import documents
import knowledge
import lock_policy
import media
import my_files
import office_preview
import operations
import protected_policy
import state
from studio_native import core, execute, stream

router = APIRouter(prefix="/api/chat-projects/{pid}/files")
CHAT_FILES = "chats"
UPLOAD_MAX = media.LARGE_UPLOAD_MAX
DEPTH_MAX = 20
NAME_MAX = 180
PAGE = 100
SELECTION_MAX = 100
RESULTS_FOLDER = "Результаты чата"
INDEXER: asyncio.Task | None = None
INDEX_DIRTY = False
log = logging.getLogger("studio")


class FolderIn(BaseModel):
    name: str = Field(max_length=NAME_MAX)
    parent: str | None = Field(None, max_length=64)
    reuse: bool = False


class ProjectPath(BaseModel):
    path: str = Field(max_length=(DEPTH_MAX + 1) * (NAME_MAX + 1))


class ImportFile(ProjectPath):
    size: int = Field(ge=0)


class ImportPreview(BaseModel):
    parent: str | None = Field(None, max_length=64)
    files: list[ImportFile] = Field(min_length=1, max_length=4000)


class SelectionIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=SELECTION_MAX)


class SearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=200)


class FileSearchIn(BaseModel):
    enabled: StrictBool


class SourceIn(BaseModel):
    media_id: str = Field(max_length=64)
    section: str = Field(max_length=32)
    parent: str | None = Field(None, max_length=64)


_error = core.chat_folder_error


_name = core.chat_project_file_name
_source_name = core.chat_project_source_name
_entry = core.chat_project_entry
_folder = core.chat_project_folder
_insert = core.chat_project_insert
_add = core.chat_project_add
_available_name = core.chat_available_name


# Сохранить файлы соавторов до удаления проектов и родительских папок.
preserve_member_files = core.chat_preserve_members
_results_folder_id = core.chat_results_folder


# Keep local chat results in a project folder and return their stored names in input order.
save_chat_results = core.chat_project_results
ready_attachment_count = core.chat_project_ready_count


async def store_attachments(uid, chat_id, message_id, rendered, *, limit, finalize=None):
    """Publish the files and attachment rows together, optionally in the same commit as the finished answer."""
    return await execute(core.chat_store_attachments((uid, chat_id, message_id), rendered, limit, finalize))


_children = core.chat_folder_children


ATTACHED_MEDIA = protected_policy.ATTACHED_MEDIA
PROTECTED_MEDIA = protected_policy.PROTECTED_MEDIA


def _chat_files(uid, pid, *, after="", mid="", limit=PAGE, sort: my_files.FileSort = "created",
                direction: my_files.SortDirection = "desc", public_only=False):
    return core.chat_project_file_list(uid, pid, (after, mid), (limit, public_only), sort, direction)


_visible = core.chat_media_visible


protected_media = protected_policy.media_is_protected


_readable = core.chat_media_readable
member_preview = core.chat_member_documents
_folder_totals = core.chat_folder_totals
_preview_kind = core.chat_project_preview_kind
_tree_path = core.chat_tree_path


@router.get("/locate/{mid}")
async def locate(pid: str, mid: str, request: Request):
    return core.chat_project_locate(request, pid, mid)


_pending_index = core.chat_index_pending


async def _index_file(row):
    return await execute(core.project_extract_text(row))


async def _run_indexer():
    await execute(core.project_run_indexer())


async def _index_pass() -> bool:
    """Вернуть True при временной занятости обработчиков. Файл остаётся в очереди."""
    return await execute(core.project_index_pass())


index_project_files = core.chat_schedule_index


async def stop_indexer():
    await execute(core.chat_stop_indexer())


@router.get("/index")
async def file_index(pid: str, request: Request):
    return core.chat_project_index(request, pid, None)


@router.put("/index")
async def set_file_index(pid: str, body: FileSearchIn, request: Request):
    return core.chat_project_index(request, pid, body.enabled)


@router.post("/search")
async def search(pid: str, body: SearchIn, request: Request):
    return core.chat_project_search(request, pid, body.query)


@router.get("", response_model=dict[str, Any])
async def list_files(pid: str, request: Request, parent: str | None = None, after: str = "",
                     sort: my_files.FileSort = "created", direction: my_files.SortDirection = "desc"):
    return core.chat_folder_page(request, pid, parent, (after, sort, direction))


@router.post("/folders", status_code=201)
async def mkdir(pid: str, body: FolderIn, request: Request):
    return core.chat_project_new_folder(request, pid, body)


@router.post("/import-preview")
async def import_preview(pid: str, body: ImportPreview, request: Request):
    return core.chat_project_import(request, pid, body)


BLOCK = 1 << 20
PARTIAL = {}


discard_partial = core.chat_discard_upload
stop_uploads = core.chat_stop_uploads


async def receive_block(uid, request, part):
    return await execute(core.project_receive_task(uid, request, part))


def staged_blocks(item):
    return stream(core.project_staged_blocks(item))


@router.post("/upload", status_code=201)
async def upload(pid: str, request: Request):
    return await execute(core.project_upload_task(pid, request))


@router.post("/from-section", status_code=201)
async def add_from_section(pid: str, body: SourceIn, request: Request):
    return core.chat_project_from_section(request, pid, body)


def _require_deletable(uid, row):
    core.chat_project_deletable(uid, row)


_selection = core.chat_project_selected


class Retention(BaseModel):
    days: int = Field(0, ge=0, le=3650, strict=True)
    permanent_copy: StrictBool = False


@router.post("/{item_id}/retention")
async def retention(pid: str, item_id: str, body: Retention, request: Request):
    return core.project_file_retention(state.DB, request.state.user.id, pid, item_id, body)


expire_files = core.chat_project_expire_files
_trash = core.chat_project_recycle
_deleted = core.chat_project_deleted


@router.get("/trash")
async def deleted(pid: str, request: Request):
    return core.project_trash_cards(_deleted(request.state.user.id, pid))


@router.post("/trash/{root}/restore")
async def restore(pid: str, root: str, request: Request):
    return core.chat_project_restore(request, pid, root)


purge_expired = core.chat_project_purge


@router.post("/delete-selection", status_code=204)
async def remove_selection(pid: str, body: SelectionIn, request: Request):
    core.chat_project_remove_selected(request, pid, body.ids)


@router.delete("/{item_id}", status_code=204)
async def remove(pid: str, item_id: str, request: Request):
    core.chat_project_remove(request, pid, item_id)


def _asset(uid: int, pid: str, item_id: str):
    return core.chat_project_asset(uid, pid, item_id)


@router.get("/preview/{item_id}")
async def preview(pid: str, item_id: str, request: Request, page: int | None = Query(None, ge=1), source: bool = False):
    return await execute(core.project_show_file(request.state.user.id, pid, item_id, source, page))


@router.post("/translation-source")
async def translation_source(pid: str, body: ProjectPath, request: Request):
    """Select an owned, unprotected file for the translation form without putting its path in the URL."""
    return await execute(core.project_translation_source(request.state.user.id, pid, body.path, request))


@router.get("/content/{item_id}")
async def content(pid: str, item_id: str, request: Request):
    return await execute(core.chat_project_content(request, pid, item_id))


_archive_asset = core.chat_archive_asset
_archive_rows = core.chat_zip_rows
_archive_entries = core.chat_zip_entries


@router.get("/zip")
async def download_zip(pid: str, request: Request, parent: str | None = None,
                       item: list[str] | None = Query(default=None), check: bool = False):
    return await execute(core.project_prepare_zip(request.state.user.id, pid, request, parent, item, check))
