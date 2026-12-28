"""Project folders and files, stored in Studio media. Files from chat history follow their chat."""
import asyncio
import logging
from pathlib import PurePosixPath
import sqlite3
import tempfile
import unicodedata
from typing import Any
import uuid
from urllib.parse import unquote, urlencode

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StrictBool
from starlette.concurrency import iterate_in_threadpool

import auth
import chat_projects
import clock
import documents
import forms
import knowledge
import lock_policy
import media
import my_files
import office_preview
import operations
import protected_policy
import state
from studio_native import core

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


def _error(status, code, message):
    return HTTPException(status, {"code": code, "message": message})


def _name(raw: str) -> str:
    name = core.project_name(unicodedata.normalize("NFC", raw), NAME_MAX, False)
    if name is None:
        raise _error(422, "invalid", "недопустимое имя файла или папки")
    return name


def _source_name(raw: str) -> str:
    return core.project_name(unicodedata.normalize("NFC", raw), NAME_MAX, True)


def _entry(pid: str, item_id: str):
    row = core.project_tree_read(state.DB, pid, item_id, clock.NOW(), False)
    if row is None:
        raise _error(404, "gone", "файл или папка не найдены")
    return row


def _folder(pid: str, parent: str | None, *, mkdir=False) -> int:
    try:
        return core.folder_depth(pid, parent, _entry, mkdir, DEPTH_MAX)
    except ValueError as exc:
        if str(exc) == "depth":
            raise _error(422, "invalid", "достигнут предел вложенности папок") from None
        raise _error(404, "gone", "папка не найдена") from None


def _touch_folder(pid, parent, when):
    if parent is not None:
        core.dialog_folder_touch(state.DB, when, parent, pid)


def _insert(uid, pid, parent, name, mid=None, section=None, *, mtime=None):
    item_id = uuid.uuid4().hex
    now = clock.NOW()
    try:
        with state.transaction(nested=False):
            _add(item_id, uid, pid, parent, name, now, mid, section, mtime)
    except sqlite3.IntegrityError as exc:
        if exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_UNIQUE:
            raise _error(409, "exists", "файл или папка с таким именем уже есть") from None
        raise
    return {"id": item_id}


def _add(item_id, uid, pid, parent, name, now, mid=None, section=None, mtime=None):
    core.project_tree_insert(state.DB, (item_id, uid, pid, parent), name, now, (mid, section, mtime), index_project_files)


def _available_name(pid, parent, raw):
    return core.content_available_name(state.DB, pid, parent, _source_name(raw), NAME_MAX)


def preserve_member_files(uid):
    """Сохранить файлы соавторов до удаления проектов и родительских папок."""
    core.project_preserve_members(state.DB, uid, chat_projects.inbox, _available_name, clock.NOW)


def _results_folder_id(pid: str) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"studio:chat-results:{pid}").hex


def save_chat_results(uid, chat_id, files, *, server_id=None):
    """Keep local chat results in a project folder and return their stored names in input order."""
    options = chat_projects.access, _results_folder_id, RESULTS_FOLDER, clock.NOW, _error, my_files.PROTECTED
    return core.project_chat_results(state.DB, uid, chat_id, files, server_id, options,
                                     (_available_name, lambda: uuid.uuid4().hex, _add))


def ready_attachment_count(uid, chat_id, message_id):
    return core.project_ready_count(state.DB, uid, chat_id, message_id, (operations.check, _error, my_files.PROTECTED))


async def store_attachments(uid, chat_id, message_id, rendered, *, limit, finalize=None):
    """Publish the files and attachment rows together, optionally in the same commit as the finished answer."""
    saved = []
    try:
        for name, mime, data in rendered:
            saved.append((name, await media.save_async(uid, data, mime, name)))
        if ready_attachment_count(uid, chat_id, message_id) + len(saved) > limit:
            raise _error(409, "limit", "Достигнут предел файлов для одного ответа.")
        with state.transaction(nested=False):
            names = core.project_publish_files(state.DB, uid, chat_id, message_id, saved, finalize,
                                               (save_chat_results, uuid.uuid4, clock.NOW, _error))
    except BaseException:
        for _, mid in saved:
            await media.delete_async(uid, mid)
        raise
    return names


def _children(pid, parent):
    return core.project_tree_read(state.DB, pid, parent, clock.NOW(), True)


ATTACHED_MEDIA = protected_policy.ATTACHED_MEDIA
PROTECTED_MEDIA = protected_policy.PROTECTED_MEDIA


def _chat_files(uid, pid, *, after="", mid="", limit=PAGE, sort: my_files.FileSort = "created",
                direction: my_files.SortDirection = "desc", public_only=False):
    order = my_files.media_file_order(sort, direction)
    return core.project_dialog_files(state.DB, uid, pid, (ATTACHED_MEDIA, PROTECTED_MEDIA), order,
                                     (after, mid), (limit, public_only))


def _visible(uid, mid):
    closed = lock_policy.RESTRICTED.get() if lock_policy.RESTRICTED_UID.get() in (None, uid) else ()
    return not closed or not (lock_policy.media_sections(uid, mid) & closed)


protected_media = protected_policy.media_is_protected


def _readable(uid, author, mid):
    return _visible(uid, mid) if uid == author else not protected_media(author, mid)


def member_preview(uid, pid):
    return core.project_member_documents(state.DB, uid, pid, clock.NOW(), PROTECTED_MEDIA,
                                         (_chat_files, lock_policy.restricted_media, _source_name))


def _folder_totals(uid, pid, parent, children):
    return core.project_directory_sizes(state.DB, uid, pid, parent, children,
                                        (clock.NOW, lock_policy.restricted_media), PROTECTED_MEDIA)


def _preview_kind(name, mime):
    return core.project_file_kind(name, mime, office_preview.EXTENSIONS, my_files.PREVIEW_MEDIA, my_files.PREVIEW_TEXT)


def _tree_path(pid, row):
    return core.project_breadcrumb(row, pid, _entry)


@router.get("/locate/{mid}")
async def locate(pid: str, mid: str, request: Request):
    uid = request.state.user.id
    chat_projects.access(uid, pid)
    result = core.project_locate_media(state.DB, uid, pid, mid, clock.NOW(), CHAT_FILES,
                                       (_readable, _tree_path, _chat_files, _visible))
    if result is None:
        raise _error(404, "gone", "файл или папка не найдены")
    return result


def _pending_index(pid=None, *, after=0):
    return core.project_index_pending(state.DB, documents.DOC_MAX, pid, after)


async def _index_file(row):
    name = row["name"]
    suffix = PurePosixPath(name.lower()).suffix
    if suffix not in (*documents.SUFFIXES, *office_preview.EXTENSIONS) or protected_media(row["user_id"], row["media_id"]):
        return ""
    try:
        data = await asyncio.to_thread(core.dialog_file_read, media.path(row["user_id"], row["media_id"]),
                                       documents.DOC_MAX + 1)
        if not data or len(data) > documents.DOC_MAX:
            return ""
        if suffix not in documents.SUFFIXES:
            data, name = await office_preview.convert(data, suffix), "preview.pdf"
        return await asyncio.to_thread(documents.extract, name, data)
    except documents.DocumentError as error:
        if error.status == 429:
            raise
        if str(error) == documents.SCAN:
            return ""
        log.info("поиск проекта: файл не проиндексирован")
        return None
    except (OSError, HTTPException, office_preview.PreviewError):
        return None


async def _run_indexer():
    global INDEX_DIRTY
    while True:
        INDEX_DIRTY = False
        if await _index_pass():
            await clock.SLEEP(1)
        elif not INDEX_DIRTY:
            return


async def _index_pass() -> bool:
    """Вернуть True при временной занятости обработчиков. Файл остаётся в очереди."""
    after = 0
    while row := _pending_index(after=after):
        after = row["seq"]
        try:
            text = await _index_file(row)
        except documents.DocumentError:
            return True
        except Exception as exc:
            log.warning("поиск проекта: ошибка индексирования (%s)", type(exc).__name__)
            text = None
        if core.project_index_complete(state.DB, documents.DOC_MAX, row, text, protected_media, clock.NOW):
            continue
        await asyncio.sleep(0)
    return False


def index_project_files(pid=None):
    global INDEXER, INDEX_DIRTY
    if INDEXER is not None and not INDEXER.done():
        INDEX_DIRTY = True
        return
    if core.project_index_enabled(state.DB, pid):
        INDEXER = asyncio.create_task(_run_indexer())


async def stop_indexer():
    global INDEXER
    if INDEXER is not None:
        INDEXER.cancel()
        await asyncio.gather(INDEXER, return_exceptions=True)
        INDEXER = None


@router.get("/index")
async def file_index(pid: str, request: Request):
    row = chat_projects.access(request.state.user.id, pid)
    return {"enabled": bool(row["file_search"])}


@router.put("/index")
async def set_file_index(pid: str, body: FileSearchIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.require(uid, pid)
    with state.transaction(nested=False):
        core.project_index_change(state.DB, pid, body.enabled)
    if body.enabled:
        index_project_files(pid)
    return {"enabled": body.enabled}


@router.post("/search")
async def search(pid: str, body: SearchIn, request: Request):
    uid = request.state.user.id
    project = chat_projects.access(uid, pid)
    query = unicodedata.normalize("NFC", body.query.strip()).casefold()
    config = PAGE, CHAT_FILES, documents.DOC_MAX, {*documents.SUFFIXES, *office_preview.EXTENSIONS}
    checks = knowledge._match, clock.NOW, _visible, protected_media, _tree_path, _readable, _chat_files
    result = core.project_document_search(state.DB, uid, pid, query, bool(project["file_search"]), config, checks)
    if result.get("index", {}).get("pending"):
        index_project_files(pid)
    return result


@router.get("", response_model=dict[str, Any])
async def list_files(pid: str, request: Request, parent: str | None = None, after: str = "",
                     sort: my_files.FileSort = "created", direction: my_files.SortDirection = "desc"):
    uid = request.state.user.id
    chat_projects.access(uid, pid)
    expire_files(pid)
    helpers = _chat_files, _visible, _preview_kind, _folder, clock.NOW, _folder_totals, _readable, _results_folder_id
    return core.project_folder_page(state.DB, uid, pid, parent, (after, sort, direction), (PAGE, CHAT_FILES), helpers)


@router.post("/folders", status_code=201)
async def mkdir(pid: str, body: FolderIn, request: Request):
    checks = operations.check, chat_projects.access, _folder, _name, _insert
    return core.project_new_folder(state.DB, request.state.user.id, pid, body, checks)


@router.post("/import-preview")
async def import_preview(pid: str, body: ImportPreview, request: Request):
    uid = request.state.user.id
    chat_projects.access(uid, pid, write=True)
    depth = _folder(pid, body.parent)
    files = ((unicodedata.normalize("NFC", f.path), f.size) for f in body.files)
    issues = core.project_import(files, body.parent, lambda parent: _children(pid, parent),
                                 DEPTH_MAX - depth, NAME_MAX, UPLOAD_MAX)
    return {"issues": issues}


BLOCK = 1 << 20
PARTIAL = {}


def discard_partial(uid, item):
    core.project_discard_upload(PARTIAL, uid, item)


def stop_uploads(uid):
    if item := PARTIAL.get(uid):
        discard_partial(uid, item)


async def receive_block(uid, pid, parent, name, request):
    root = request.headers.get("x-studio-upload-checksum", "")
    bounds = core.project_block(request.headers.get("content-range", ""), root, UPLOAD_MAX, BLOCK)
    if bounds is None:
        raise _error(422, "upload", "Проверьте диапазон и контрольную сумму файла")
    start, end, size = bounds
    raw = await forms.read_body(request, BLOCK)
    key = pid, parent, name, size, root
    checks = operations.check, chat_projects.access, _folder, _error
    callbacks = tempfile.TemporaryFile, state.CFG.tmp_dir, asyncio.get_running_loop, discard_partial
    item, block_hash = core.project_receive_block(PARTIAL, uid, key, raw, (start, end, UPLOAD_MAX, BLOCK), checks, callbacks)
    if block_hash is not None:
        try:
            from async_file import file_io
            await file_io(core.project_write_block, item["file"], start, raw)
        finally:
            core.project_release_block(PARTIAL, uid, item, False)
        auth.recheck(request)
    core.project_accept_block(PARTIAL, uid, item, block_hash, (end, size, root), _error)
    return item


async def staged_blocks(item):
    from async_file import file_io
    stream = item["file"]
    await file_io(stream.seek, 0)
    for digest in item["hashes"]:
        yield await file_io(core.project_read_block, stream, BLOCK, digest, _error)


@router.post("/upload", status_code=201)
async def upload(pid: str, request: Request):
    uid = request.state.user.id
    checks = operations.check, chat_projects.access, _folder, _name, unquote, _error
    parent, name, mime, mtime = core.project_upload_start(
        uid, pid, request.headers, UPLOAD_MAX, (my_files.PREVIEW_MEDIA, my_files.PREVIEW_TEXT), checks)
    staged = None
    try:
        if "content-range" in request.headers or "x-studio-upload-checksum" in request.headers:
            staged = await receive_block(uid, pid, parent, name, request)
            if not staged["busy"]:
                return {"size": staged["offset"], "done": False}
        mid = await media.save_stream(uid, staged_blocks(staged) if staged else request.stream(), mime, name, UPLOAD_MAX)
    except media.TooBig:
        raise _error(413, "too_large", "файл больше 1 ГиБ") from None
    except (OSError, media.StorageError):
        raise HTTPException(503, forms.STORAGE) from None
    finally:
        if staged and staged["busy"]:
            core.project_release_block(PARTIAL, uid, staged, True)
    try:
        auth.recheck(request)
        return core.project_upload_commit(uid, pid, (parent, name, mid, mtime), staged,
                                          (operations.check, chat_projects.access, _folder, _insert))
    except BaseException:
        await media.delete_async(uid, mid)
        raise


@router.post("/from-section", status_code=201)
async def add_from_section(pid: str, body: SourceIn, request: Request):
    checks = (operations.check, chat_projects.access, _folder, lock_policy.require_media, protected_media,
              _source_name, _insert)
    return core.project_section_file(request.state.user.id, pid, body, my_files, checks, _error)


def _require_deletable(uid, row):
    mid = row["media_id"]
    if mid and not _readable(uid, row["user_id"], mid):
        lock_policy.require_media(row["user_id"], mid)
        raise _error(404, "gone", "файл не найден")


def _selection(pid, ids):
    try:
        return core.project_selected_rows(pid, ids, SELECTION_MAX, _entry)
    except ValueError as exc:
        raise _error(422, "invalid", str(exc)) from None


class Retention(BaseModel):
    days: int = Field(0, ge=0, le=3650, strict=True)
    permanent_copy: StrictBool = False


@router.post("/{item_id}/retention")
async def retention(pid: str, item_id: str, body: Retention, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.require(uid, pid)
    row = _entry(pid, item_id)
    mid = row["media_id"]
    if not mid or row["user_id"] != uid or protected_media(uid, mid) or not _visible(uid, mid):
        raise _error(404, "gone", "файл не найден")
    if body.permanent_copy:
        title = _available_name(pid, row["parent_id"], row["name"])
        copy_id = uuid.uuid4().hex
        with state.transaction():
            core.content_preserve(state.DB, row, uid, pid, item_id, title, (copy_id, clock.NOW, _add))
        return {"id": copy_id}
    return core.project_save_ttl(state.DB, item_id, body.days, clock.NOW())


def expire_files(pid=None):
    core.project_expire_files(state.DB, pid, clock.NOW, _visible, _trash)


def _trash(uid, pid, selected):
    with state.transaction(nested=False):
        core.project_archive_tree(state.DB, uid, pid, selected, clock.NOW(), (_require_deletable, uuid.uuid4, _touch_folder))


def _deleted(uid, pid, root=None):
    import trash
    return iter(core.project_deleted_groups(state.DB, uid, pid, root, trash.TRASH_SEC,
                                            (chat_projects.access, expire_files, clock.NOW, _readable)))


@router.get("/trash")
async def deleted(pid: str, request: Request):
    return core.project_trash_cards(_deleted(request.state.user.id, pid))


@router.post("/trash/{root}/restore")
async def restore(pid: str, root: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    group = next(_deleted(uid, pid, root), None)
    if not group:
        raise _error(404, "gone", "запись корзины не найдена")
    with state.transaction(nested=False):
        return core.project_restore_tree(state.DB, pid, group, root, (_available_name, lambda: uuid.uuid4().hex, _add),
                                         clock.NOW)


def purge_expired(edge):
    expire_files()
    with state.transaction(nested=False):
        return core.project_purge_trash(state.DB, edge, media.referenced, media.queue)


@router.post("/delete-selection", status_code=204)
async def remove_selection(pid: str, body: SelectionIn, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    _trash(uid, pid, _selection(pid, body.ids))


@router.delete("/{item_id}", status_code=204)
async def remove(pid: str, item_id: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    chat_projects.access(uid, pid, write=True)
    row = _entry(pid, item_id)
    _require_deletable(uid, row)
    mid = row["media_id"]
    if mid is None and core.dialog_has_children(state.DB, item_id):
        raise _error(409, "not_empty", "сначала удалите содержимое папки")
    _trash(uid, pid, [row])


def _asset(uid: int, pid: str, item_id: str):
    checks = chat_projects.access, _chat_files, _entry, lock_policy.require_media, _readable
    fields = core.project_resolve_asset(uid, pid, item_id, checks)
    if fields is None:
        raise _error(404, "gone", "файл не найден")
    return fields


@router.get("/preview/{item_id}")
async def preview(pid: str, item_id: str, request: Request, page: int | None = Query(None, ge=1), source: bool = False):
    author, mid, name, mime = _asset(request.state.user.id, pid, item_id)
    if source:
        return await my_files.local_source(author, mid)
    kind = _preview_kind(name, mime)
    if kind in ("html", "svg") and protected_media(author, mid):
        raise _error(409, "protected", my_files.PROTECTED)
    return await my_files.local_preview(author, mid, name, kind=kind, page=page)


@router.post("/translation-source")
async def translation_source(pid: str, body: ProjectPath, request: Request):
    """Select an owned, unprotected file for the translation form without putting its path in the URL."""
    uid = request.state.user.id
    if "translate" in lock_policy.RESTRICTED.get():
        raise _error(423, "screen_locked", "студия заперта")
    chat_projects.access(uid, pid)
    parent = core.project_path_id(state.DB, uid, pid, body.path, DEPTH_MAX, _name)
    if parent is None:
        raise _error(404, "gone", "файл не найден")
    _, mid, name, _ = _asset(uid, pid, parent)
    if protected_media(uid, mid):
        raise _error(409, "protected", my_files.PROTECTED)
    path = media.path(uid, mid)
    try:
        data = await asyncio.to_thread(core.dialog_file_read, path, documents.DOC_MAX + 1)
    except OSError:
        raise HTTPException(503, forms.STORAGE) from None
    auth.recheck(request)
    if "translate" in lock_policy.RESTRICTED.get():
        raise _error(423, "screen_locked", "студия заперта")
    if _asset(uid, pid, parent)[1] != mid or protected_media(uid, mid):
        raise _error(404, "gone", "файл не найден")
    if len(data) > documents.DOC_MAX:
        raise _error(413, "too_large", "файл больше 20 МиБ")
    return Response(data, media_type="application/octet-stream", headers={
        "Cache-Control": "no-store", "Content-Disposition": media.disposition(name)})


@router.get("/content/{item_id}")
async def content(pid: str, item_id: str, request: Request):
    author, mid, name, _ = _asset(request.state.user.id, pid, item_id)
    return await media.serve(author, mid, request, filename=name, cache="no-store")


def _archive_asset(assets, row, mid):
    return core.project_archive_source(assets, row, mid, state.CFG.media_dir, protected_media, _error)


def _archive_rows(uid, pid, assets, rows, *, selected=False):
    def asset(row, mid, strict):
        lock_policy.require_media(row["user_id"], mid)
        if _readable(uid, row["user_id"], mid):
            return _archive_asset(assets, row, mid)
        if strict:
            raise _error(404, "gone", "файл или папка не найдены")
        return None

    return core.project_zip_tree(rows, lambda parent: _children(pid, parent), asset, selected)


def _archive_entries(uid, pid, parent, assets):
    checks = _folder, _children, _archive_rows, _chat_files, lock_policy.require_media, _archive_asset, _error
    return core.project_zip_entries(uid, pid, parent, assets, (CHAT_FILES, NAME_MAX), checks)


@router.get("/zip")
async def download_zip(pid: str, request: Request, parent: str | None = None,
                       item: list[str] | None = Query(default=None), check: bool = False):
    uid = request.state.user.id
    project = chat_projects.access(uid, pid)
    assets = {}
    if item:
        if parent == CHAT_FILES:
            checks = _chat_files, lock_policy.require_media, _archive_asset, _error
            entries = core.project_zip_selection(uid, pid, item, assets, (SELECTION_MAX, NAME_MAX), checks)
        else:
            entries = _archive_rows(uid, pid, assets, _selection(pid, item), selected=True)
        title = project["name"]
    else:
        entries = _archive_entries(uid, pid, parent, assets)
        title = _entry(pid, parent)["name"] if parent and parent != CHAT_FILES else project["name"]
    if assets:
        try:
            await asyncio.to_thread(core.dialog_archive_check, list(assets))
        except OSError:
            raise _error(409, "missing", "выбранный файл недоступен в хранилище") from None
    if check:
        query = urlencode([(key, value) for key, value in request.query_params.multi_items() if key != "check"])
        return {"url": request.url.path + ("?" + query if query else "")}

    async def stream():
        chunks = media._zip_chunks(entries, media.user_zone(uid), strict=True)
        try:
            async for file, block in iterate_in_threadpool(chunks):
                if not core.project_zip_live(uid, pid, request.state.digest, assets, file, lock_policy,
                                             (chat_projects.access, protected_media)):
                    raise media.StorageError("доступ к файлу архива изменился")
                yield block
        finally:
            await asyncio.to_thread(chunks.close)

    return StreamingResponse(stream(), media_type="application/zip",
                             headers={"Content-Disposition": media.disposition(_source_name(title) + ".zip"),
                                      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
