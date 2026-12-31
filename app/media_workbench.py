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
from studio_native import core, execute, stream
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
    return await execute(core.workbench_start_broker())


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
    return core.workbench_capabilities(spool, config, media_proxy, time.time)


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
    return await execute(core.workbench_load_library(request.state.user.id, directory, None))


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
    return await execute(core.workbench_browse_library(request.state.user.id, parent, source))


@router.post("/library")
async def change_library(request: Request, body: LibraryChange):
    return await execute(core.workbench_change_library(request.state.user.id, body))


@router.get("/library/zip")
async def download_selection(request: Request, item: list[str] = Query(min_length=1, max_length=100)):
    root, uid = library_root(), request.state.user.id
    files = await asyncio.to_thread(core.library_zip_request, root, uid, item)
    return StreamingResponse(_archive(request, files), media_type="application/zip",
                             headers={"Cache-Control": "private, no-store",
                                      "Content-Disposition": media.disposition("media.zip")})


@router.get("/library/{ident}")
async def download_asset(ident: str, request: Request, preview: bool = False):
    target, fields = await asyncio.to_thread(core.library_asset_request, library_root(), request.state.user.id,
                                            ident, preview)
    return FileResponse(target, **fields)


@router.get("/jobs")
async def list_jobs(request: Request):
    return core.workbench_list_jobs(request.state.user.id)


@router.get("/updates/{kind}")
async def updates(kind: Literal["download", "edit"]):
    try:
        return await execute(core.workbench_updates(kind))
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        fail(502, "media_updates", "Не удалось проверить обновления")


async def check_library(request, path, sources=()):
    return await execute(core.workbench_load_library(request.state.user.id, path, (request, sources)))


def check_queue(path, uid, inputs=0):
    core.workbench_queue(path, uid, inputs)


def stage(folder, job, *, phase="uploading"):
    core.worker_stage(folder, job, phase, spool, media_proxy.youtube_cookies, fail, _job_metadata)
    return describe(folder, job)


def limits(download, confirmed):
    if error := core.media_confirm(download, confirmed, os.environ):
        fail(*error)


@router.post("/jobs", status_code=201)
async def new_job(body: NewJob, request: Request):
    return await execute(core.workbench_start_request(request.state.user.id, body, request))


@router.post("/jobs/{ident}/resume", status_code=201)
async def resume(ident: str, body: ResumeDownload, request: Request):
    return await execute(core.workbench_resume_request(request.state.user.id, ident, body, request))


def uploading(path):
    core.workbench_upload_check(path, STAGED, spool.status, fail)


@router.put("/jobs/{ident}/input", status_code=204)
async def upload(ident: str, request: Request):
    def filename():
        return relative(unquote(request.headers.get("x-studio-filename", "")))

    await execute(core.workbench_upload_input(request, ident, filename))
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
    job, archive, contents = await execute(core.workbench_download_result(request, ident, file, changed))
    if archive:
        return StreamingResponse(_archive(request, contents),
                                 media_type="application/zip",
                                 headers=core.media_result_headers("media.zip", True))
    target, size, headers = contents
    return media.ranged_file(target, size, "application/octet-stream", request, headers,
                             lambda: lock_policy.stream_live(request.state.digest, job["owner"], {"media"}),
                             opener=spool.open_regular)


def result_asset(path, names, file):
    return core.media_result_asset(path, names, file, spool.read, library.asset, _output_file, HTTPException)


def _output_file(path, name):
    return core.media_output_path(path, name, spool, HTTPException)


def transcribe_type(filename):
    return core.media_transcribe_type(filename, forms.AUDIO_EXT, TRANSCRIBE_EXTRA)


def result_bytes(path):
    return stream(core.workbench_result_bytes(path))


def finished_file(request, ident, file):
    path, _ = owned(request, ident)
    return result_asset(path, core.workbench_results(path, spool, True, fail), file)


@router.post("/jobs/{ident}/result/{file}/send", status_code=201)
async def send_result(ident: str, file: int, body: ResultDestination, request: Request):
    return await execute(core.workbench_publish_result(request, ident, file, body))


@router.post("/jobs/{ident}/result/{file}/transcribe", status_code=202)
async def transcribe(ident: str, file: int, request: Request):
    return await execute(core.workbench_transcribe_result(request, ident, file))


def _archive(request, entries):
    uid = request.state.user.id
    chunks = media._zip(entries, media.user_zone(uid), strict=True, opener=spool.open_regular)
    return stream(core.media_archive_chunks(chunks, iterate_in_threadpool, request, uid, None))
