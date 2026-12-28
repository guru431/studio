"""Authenticated forms, staged uploads and private results for the Media section."""
import asyncio
import os
import shutil
import stat
import time
import uuid
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import quote, unquote

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

import audio
import auth
import chat
import chat_project_files
import chat_projects
import clock
import forms
import media
import lock_policy
from starlette.concurrency import iterate_in_threadpool
import media_broker
import media_library as library
import media_proxy
import media_spool as spool
import my_files
import operations
import presets
import security
import state
import transcripts
from studio_native import core
from media_options import SOURCE_MAX, Destination, EditPreset, NewJob, Options

router = APIRouter(prefix="/api/media-workbench")
FILE_MAX = 256
STAGED = set()
BROKER = None
RELEASES = {}
JOB_POLICIES = {}
PRESET_SECTION = "media"
TRANSCRIBE_EXTRA = {".mkv": "video/x-matroska", ".avi": "video/x-msvideo", ".ts": "video/mp2t",
                    ".mpeg": "video/mpeg", ".mpg": "video/mpeg", ".wma": "audio/x-ms-wma"}
LIBRARY_PREVIEW_TYPES = {**my_files.PREVIEW_MEDIA, **TRANSCRIBE_EXTRA,
                         ".m4a": "audio/mp4", ".m4b": "audio/mp4", ".opus": "audio/ogg",
                         ".m4v": "video/mp4", ".ogv": "video/ogg", ".avif": "image/avif"}


class ResultDestination(BaseModel):
    kind: Literal["chat", "project"]
    id: str = Field(min_length=1, max_length=64)


class ResumeDownload(Options):
    direct: bool = False
    cookies: bool = False


def fail(status, code, message):
    raise HTTPException(status, {"code": code, "message": message})


def config():
    return core.broker_settings(os.environ)


def _job_metadata(path, job=None):
    return core.worker_metadata(JOB_POLICIES, path, job, spool.read)


def _job_allowed(token):
    return core.worker_authorized(token, spool, _job_metadata, state.DB)


def _policy(token):
    return core.media_job_policy(token, _job_allowed, spool, _job_metadata, media_proxy, media_broker.Proxy, config)


async def start_broker():
    global BROKER
    root = spool.root()
    if root is None:
        return None
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    socket = root / "egress.sock"
    if socket.exists() and stat.S_ISSOCK(socket.stat().st_mode):
        socket.unlink()
    broker = media_broker.Broker(socket, _policy, job_allowed=_job_allowed)
    await broker.start()
    BROKER = broker
    return broker


def root():
    return core.media_check_worker(spool, time.time, HTTPException)


def owned(request, ident):
    return core.media_owner_job(spool, ident, request.state.user.id, _job_metadata, HTTPException)


def stop_user(uid, *, purge=False):
    core.media_signal_stop(uid, purge, spool, BROKER, library.purge)


def relative(name):
    if not core.library_path(name):
        fail(422, "name", "Недопустимое имя файла или папки")
    return PurePosixPath(name)


def continuation(path):
    return path.with_name(uuid.uuid5(uuid.NAMESPACE_URL, "studio:media:resume:" + path.name).hex)


def describe(path, job, *, details=False, offset=0):
    return core.media_job_view(path, job, details, offset, spool,
                               (library.read, transcribe_type, continuation, _read_log))


def _read_log(path):
    return core.spool_log(path / "log.txt", spool.open_regular, 32768)


@router.get("/presets")
async def list_presets(request: Request):
    return {"items": presets.items(request.state.user.id, PRESET_SECTION)}


@router.post("/presets", status_code=201)
async def save_preset(request: Request):
    try:
        body = EditPreset.model_validate_json(await forms.read_body(request, 8192))
    except ValidationError:
        fail(422, "input", "Проверьте имя и параметры пресета")
    return presets.save(request.state.user.id, PRESET_SECTION,
                        body.name, body.model_dump(exclude={"name"}, mode="json"))


@router.delete("/presets/{preset_id}", status_code=204)
async def delete_preset(preset_id: str, request: Request):
    return presets.remove(request.state.user.id, PRESET_SECTION, preset_id)


async def capabilities():
    path = spool.root()
    worker = spool.read(path / "worker.json", {}) if path else {}
    settings = config()
    proxy = media_proxy.server()
    return core.media_capabilities(worker, settings, proxy is not None, media_proxy.address(proxy.url) if proxy else None,
                                   spool.UPLOAD_MAX, time.time())


@router.get("")
async def get_capabilities(request: Request):
    personal = media_proxy.unseal(media_proxy.personal_sealed(request.state.user.id))
    return {**await capabilities(), "personal_proxy": media_proxy.address(personal)}


@router.put("/youtube-cookies", status_code=204)
async def save_youtube_cookies(request: Request):
    data = await forms.read_body(request, spool.COOKIE_MAX)
    auth.recheck(request)
    operations.check(request.state.user.id)
    media_proxy.save_youtube_cookies(request.state.user.id, data)


@router.delete("/youtube-cookies", status_code=204)
async def delete_youtube_cookies(request: Request):
    core.media_forget_cookies(state.DB, request.state.user.id)


@router.put("/proxy")
async def save_proxy(request: Request):
    url = await media_proxy.read_url(request)
    return {"personal_proxy": media_proxy.save_personal(request.state.user.id, url)}


class BudgetIn(BaseModel):
    kind: Literal["edit", "download"]
    destination: Destination


@router.post("/budget")
async def budget(request: Request, body: BudgetIn):
    directory, _ = root()
    entries = await asyncio.to_thread(library.read, directory, request.state.user.id)
    return {"found": bool(entries), **library.usage(entries)}


class LibraryChange(BaseModel):
    action: Literal["mkdir", "move", "delete"]
    parent: str = Field("", max_length=32)
    name: str = Field("", max_length=100)
    ids: list[str] = Field(default_factory=list, max_length=100)


def library_root():
    path = spool.root()
    if path is None:
        fail(503, "media_worker", "Обработчик медиа на сервере недоступен")
    return path


@router.get("/library")
async def browse(request: Request, parent: str = "", source: list[str] = Query(default=[], max_length=SOURCE_MAX)):
    if spool.root() is None and not parent and not source:
        return {"available": False}
    root, uid = library_root(), request.state.user.id
    try:
        entries = await asyncio.to_thread(library.read, root, uid)
        if source:
            files = await asyncio.to_thread(library.source_files, entries, source)
            try:
                return core.library_source_list(files, SOURCE_MAX)
            except ValueError as exc:
                fail(*exc.args)
        data = await asyncio.to_thread(library.children, entries, parent, legacy_dir=library.directory(root, uid))
        core.media_previews(data["items"], LIBRARY_PREVIEW_TYPES)
        disk = await asyncio.to_thread(shutil.disk_usage, spool.storage(root))
        return {**data, "disk_free": disk.free, "disk_floor": spool.DISK_FLOOR}
    except KeyError:
        fail(404, "not_found", "Папка не найдена")


@router.post("/library")
async def change_library(request: Request, body: LibraryChange):
    uid = request.state.user.id
    operations.check(uid)
    try:
        name = core.library_change_name(body.action, body.name, body.ids)
    except ValueError as exc:
        fail(*exc.args)
    try:
        ident = await asyncio.to_thread(library.change, library_root(), uid, body.action, body.ids,
                                        body.parent, name)
        return {"id": ident}
    except KeyError:
        fail(404, "not_found", "Файл не найден")
    except library.Conflict:
        fail(409, "media_conflict", "Проверьте папку назначения и совпадения имён")


@router.get("/library/zip")
async def download_selection(request: Request, item: list[str] = Query(min_length=1, max_length=100)):
    root, uid = library_root(), request.state.user.id
    try:
        entries = await asyncio.to_thread(library.read, root, uid)
        files = core.library_zip(entries, item, root, uid, library.file_path)
    except (KeyError, ValueError):
        fail(404, "not_found", "Файл не найден")
    return StreamingResponse(_archive(request, files), media_type="application/zip",
                             headers={"Cache-Control": "private, no-store",
                                      "Content-Disposition": media.disposition("media.zip")})


@router.get("/library/{ident}")
async def download_asset(ident: str, request: Request, preview: bool = False):
    try:
        target, name = await asyncio.to_thread(library.asset, library_root(), request.state.user.id, ident)
    except KeyError:
        fail(404, "not_found", "Файл не найден")
    fields = core.library_response(name, preview, LIBRARY_PREVIEW_TYPES)
    if fields is None:
        fail(415, "preview", "Предпросмотр недоступен")
    return FileResponse(target, **fields)


@router.get("/jobs")
async def list_jobs(request: Request):
    path = spool.root()
    folders = spool.jobs(path) if path is not None else ()
    items = core.media_job_list(folders, request.state.user.id, spool.read,
                                lambda folder: (folder / "purge").exists(), describe)
    return core.media_job_page(items)


@router.get("/updates/{kind}")
async def updates(kind: Literal["download", "edit"]):
    _, worker = root()
    tool = "yt-dlp" if kind == "download" else "ffmpeg"
    if cached := core.media_release_cache(RELEASES, worker, tool, clock.NOW(), None):
        return cached
    try:
        if tool == "yt-dlp":
            response = await state.HTTP.get("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest",
                                            timeout=8, follow_redirects=False)
            response.raise_for_status()
            latest = core.json_decode(response.content)["tag_name"]
        else:
            response = await state.HTTP.get("https://ffmpeg.org/download.html", timeout=8, follow_redirects=False)
            response.raise_for_status()
            latest = response.text
        latest = core.media_release(latest, tool == "ffmpeg")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        fail(502, "media_updates", "Не удалось проверить обновления")
    return core.media_release_cache(RELEASES, worker, tool, clock.NOW(), latest)


async def check_library(request, path, sources=()):
    uid = request.state.user.id
    entries = await asyncio.to_thread(library.read, path, uid)
    auth.recheck(request)
    operations.check(uid)
    if error := core.media_source_status(entries, sources, library.usage(entries)["free"]):
        fail(*error)
    return entries


def check_queue(path, uid, inputs=0):
    # Staging and start run on this event loop. An in-flight upload owns its reservation.
    def cancel(folder, status_file):
        (folder / "cancel").touch()
        spool.write(status_file, {"state": "cancelled"})

    def age(file):
        return time.time() - file.stat().st_mtime

    if error := core.media_check_queue(path, uid, inputs, spool, STAGED, (age, cancel, shutil.disk_usage)):
        raise HTTPException(*error)


def stage(folder, job, *, phase="uploading"):
    core.worker_stage(folder, job, phase, spool, media_proxy.youtube_cookies, fail, _job_metadata)
    return describe(folder, job)


def limits(download, confirmed):
    if error := core.media_confirm(download, confirmed, os.environ):
        fail(*error)


@router.post("/jobs", status_code=201)
async def new_job(body: NewJob, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    path, worker = root()
    settings = config()
    if error := core.media_unavailable(body, worker, settings):
        fail(*error)
    if body.destination:
        relative(body.destination)
    if body.kind in {"download", "edit"}:
        await check_library(request, path, body.sources)
    check_queue(path, uid, core.media_job_inputs(body, spool.UPLOAD_MAX))
    job = body.model_dump(mode="json")
    try:
        proxy_url = core.media_stage_job(job, uid, time.time(), request.headers.get("x-studio-confirmed") == "1",
                                         os.environ, media_proxy.personal_sealed, media_proxy.server)
    except ValueError as exc:
        fail(*exc.args)
    if proxy_url:
        job["proxy_sealed"] = security.encrypt(proxy_url).decode("ascii")
    return stage(path / uuid.uuid4().hex, job)


@router.post("/jobs/{ident}/resume", status_code=201)
async def resume(ident: str, body: ResumeDownload, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    path, original = owned(request, ident)
    if not original.get("download") or spool.status(path).get("state") not in spool.INTERRUPTED:
        fail(409, "media_state", "Это задание нельзя продолжить")
    parent, worker = root()
    entries = await check_library(request, parent)
    # Recheck ownership after the yield and give repeated requests the same continuation.
    path, original = owned(request, ident)
    folder = continuation(path)
    next_job = core.media_retry_folder(folder, request, spool, owned, HTTPException)
    if next_job is not None:
        return await asyncio.to_thread(describe, folder, next_job, details=True)
    limits(original["download"], request.headers.get("x-studio-confirmed") == "1")
    job, phase = core.media_retry_stage(path, uid, original, body, worker, entries, media_proxy.server,
                                        (check_queue, spool.read, time.time), HTTPException)
    return stage(folder, job, phase=phase)


def uploading(path):
    if spool.status(path).get("state") != "uploading" or path in STAGED:
        fail(409, "media_state", "Файлы этого задания уже приняты или загружаются")


@router.put("/jobs/{ident}/input", status_code=204)
async def upload(ident: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    path, job = owned(request, ident)
    uploading(path)
    def filename():
        return relative(unquote(request.headers.get("x-studio-filename", "")))

    target, temp, limit, reserve = core.media_upload_plan(path, job, spool, FILE_MAX, filename, fail)
    STAGED.add(path)
    try:
        budget = core.TransferBudget(limit, reserve)
        with temp.open("xb") as stream:
            async for chunk in request.stream():
                core.media_upload_chunk(budget, chunk, path, temp, shutil.disk_usage, HTTPException)
                if chunk:
                    await asyncio.to_thread(stream.write, chunk)
                    os.utime(path / "status.json", None)
        if budget.size == 0:
            fail(422, "media_input", "Пустой файл")
        auth.recheck(request)
        operations.check(uid)
        core.media_finish_upload(path, temp, target, os.utime, HTTPException)
    except OSError as error:
        if error.errno in spool.SPACE_ERRORS:
            fail(507, "media_space", "Недостаточно места для обработки медиа")
        raise HTTPException(503, forms.STORAGE) from None
    finally:
        core.media_close_upload(path, temp, STAGED, spool.write)
    return Response(status_code=204)


@router.post("/jobs/{ident}/start")
async def start(ident: str, request: Request):
    operations.check(request.state.user.id)
    path, job = owned(request, ident)
    core.media_start_job(path, job, spool, uploading, lambda: any(spool.files(spool.work(path) / "inputs")),
                         HTTPException)
    return describe(path, job)


@router.get("/jobs/{ident}")
async def get_job(ident: str, request: Request, offset: int = 0):
    path, job = owned(request, ident)
    return await asyncio.to_thread(describe, path, job, details=True, offset=max(0, offset))


@router.delete("/jobs/{ident}", status_code=204)
async def stop(ident: str, request: Request, uploading_only: bool = False):
    path, _ = owned(request, ident)
    core.media_stop_job(path, uploading_only, STAGED, spool, BROKER)
    return Response(status_code=204)


@router.get("/jobs/{ident}/result")
async def result(ident: str, request: Request, file: int | None = None, changed: bool = False):
    path, job = owned(request, ident)
    info = spool.status(path)
    if info.get("state") not in {"done", "failed", "cancelled"}:
        fail(409, "media_state", "Задание ещё выполняется")
    names = spool.read(path / "files.json", [])
    if file is None and names:
        changes = spool.read(path / "changes.json", []) if changed else []
        assets = spool.read(path / "assets.json")
        indexed = await asyncio.to_thread(library.read, path.parent, job["owner"]) if assets is not None else None
        entries = core.media_selection_paths(names, changes, assets, indexed, job, path,
                                             (_output_file, library.file_path, HTTPException))
        if not await asyncio.to_thread(core.media_verify_outputs, entries):
            fail(409, "missing", "Файл результата уже недоступен")
        return StreamingResponse(_archive(request, entries),
                                 media_type="application/zip",
                                 headers=core.media_result_headers("media.zip", True))
    target, filename = await asyncio.to_thread(result_asset, path, names, file)
    with spool.open_regular(target) as stream:
        size = os.fstat(stream.fileno()).st_size
    headers = core.media_result_headers(filename, False)
    return media.ranged_file(target, size, "application/octet-stream", request, headers,
                             lambda: lock_policy.stream_live(request.state.digest, job["owner"], {"media"}),
                             opener=spool.open_regular)


def result_asset(path, names, file):
    return core.media_result_asset(path, names, file, spool.read, library.asset, _output_file, HTTPException)


def _output_file(path, name):
    return core.media_output_path(path, name, spool, HTTPException)


def transcribe_type(filename):
    return core.media_transcribe_type(filename, forms.AUDIO_EXT, TRANSCRIBE_EXTRA)


async def result_bytes(path):
    with spool.open_regular(path) as stream:
        while chunk := await audio.file_io(stream.read, 1 << 20):
            yield chunk


def finished_file(request, ident, file):
    path, _ = owned(request, ident)
    if spool.status(path).get("state") != "done":
        fail(409, "media_state", "Результат ещё не готов")
    return result_asset(path, spool.read(path / "files.json", []), file)


@router.post("/jobs/{ident}/result/{file}/send", status_code=201)
async def send_result(ident: str, file: int, body: ResultDestination, request: Request):
    target, raw_name = finished_file(request, ident, file)
    uid = request.state.user.id
    operations.check(uid)
    if body.kind == "chat":
        chat._chat_row(uid, body.id)
    else:
        chat_projects.access(uid, body.id, write=True)
    name = chat_project_files._source_name(raw_name)
    kind = my_files.preview_kind(name)
    mime = transcribe_type(name) or (kind if kind in my_files.PREVIEW_MEDIA.values() else "application/octet-stream")
    try:
        mid = await media.save_stream(uid, result_bytes(target), mime, name, chat_project_files.UPLOAD_MAX)
    except FileNotFoundError:
        fail(404, "not_found", "Файл не найден")
    except media.TooBig:
        fail(413, "too_large", "файл больше 1 ГиБ")
    except media.StorageError:
        raise HTTPException(503, forms.STORAGE) from None
    try:
        auth.recheck(request)
        operations.check(uid)
        if body.kind == "project":
            chat_projects.access(uid, body.id, write=True)
            name = chat_project_files._available_name(body.id, None, name)
            return chat_project_files._insert(uid, body.id, None, name, mid) | {"name": name, "media_id": mid}
        chat._chat_row(uid, body.id)
        item = core.media_chat_save(state.DB, uid, body.id, mid, (name, mime), uuid.uuid4, clock.NOW)
        if item is None:
            fail(404, "not_found", "Файл не найден")
        return item
    except BaseException:
        await media.delete_async(uid, mid)
        raise


@router.post("/jobs/{ident}/result/{file}/transcribe", status_code=202)
async def transcribe(ident: str, file: int, request: Request):
    target, filename = finished_file(request, ident, file)
    mime = transcribe_type(filename)
    if mime is None:
        fail(415, "format", forms.NOT_AUDIO)
    try:
        length = target.stat().st_size
    except FileNotFoundError:
        fail(404, "not_found", "Файл не найден")
    name = transcripts._name(quote(filename))
    conn, model, _ = transcripts._source(request.state.user.id, None)
    language = transcripts._language(request.headers.get("x-studio-language")) if request.headers.get("x-studio-dub") else None
    return await transcripts.enqueue_stream(request, result_bytes(target), name, mime, conn, model, language,
                                            length=length)


async def _archive(request, entries):
    uid = request.state.user.id
    chunks = media._zip(entries, media.user_zone(uid), strict=True, opener=spool.open_regular)
    try:
        async for chunk in iterate_in_threadpool(chunks):
            if not lock_policy.stream_live(request.state.digest, uid, {"media"}):
                return
            yield chunk
    finally:
        await asyncio.to_thread(chunks.close)
