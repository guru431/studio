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


relative = core.workbench_relative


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
    return await execute(core.workbench_settings_form(request, True))


@router.delete("/presets/{preset_id}", status_code=204)
async def delete_preset(preset_id: str, request: Request):
    return presets.remove(request.state.user.id, PRESET_SECTION, preset_id)


async def capabilities():
    return core.workbench_capabilities(spool, config, media_proxy, time.time)


@router.get("")
async def get_capabilities(request: Request):
    return await execute(core.workbench_owner_settings(request.state.user.id))


@router.put("/youtube-cookies", status_code=204)
async def save_youtube_cookies(request: Request):
    await execute(core.workbench_store_settings(request, True))


@router.delete("/youtube-cookies", status_code=204)
async def delete_youtube_cookies(request: Request):
    core.media_forget_cookies(state.DB, request.state.user.id)


@router.put("/proxy")
async def save_proxy(request: Request):
    return await execute(core.workbench_store_settings(request, False))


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


library_root = core.workbench_library_root


@router.get("/library")
async def browse(request: Request, parent: str = "", source: list[str] = Query(default=[], max_length=SOURCE_MAX)):
    return await execute(core.workbench_browse_library(request.state.user.id, parent, source))


@router.post("/library")
async def change_library(request: Request, body: LibraryChange):
    return await execute(core.workbench_change_library(request.state.user.id, body))


@router.get("/library/zip")
async def download_selection(request: Request, item: list[str] = Query(min_length=1, max_length=100)):
    return await execute(core.workbench_library_response(request, item, None))


@router.get("/library/{ident}")
async def download_asset(ident: str, request: Request, preview: bool = False):
    return await execute(core.workbench_library_response(request, ident, preview))


@router.get("/jobs")
async def list_jobs(request: Request):
    return core.workbench_list_jobs(request.state.user.id)


@router.get("/updates/{kind}")
async def updates(kind: Literal["download", "edit"]):
    return await execute(core.workbench_updates(kind))


async def check_library(request, path, sources=()):
    return await execute(core.workbench_load_library(request.state.user.id, path, (request, sources)))


def check_queue(path, uid, inputs=0):
    core.workbench_queue(path, uid, inputs)


stage = core.workbench_stage_request


limits = core.workbench_check_limits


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
    await execute(core.workbench_receive_file(request, ident))
    return Response(status_code=204)


@router.post("/jobs/{ident}/start")
async def start(ident: str, request: Request):
    return core.workbench_start_job(request, ident)


@router.get("/jobs/{ident}")
async def get_job(ident: str, request: Request, offset: int = 0):
    return await execute(core.workbench_status_request(request, ident, offset))


@router.delete("/jobs/{ident}", status_code=204)
async def stop(ident: str, request: Request, uploading_only: bool = False):
    core.workbench_stop_job(request, ident, uploading_only)
    return Response(status_code=204)


@router.get("/jobs/{ident}/result")
async def result(ident: str, request: Request, file: int | None = None, changed: bool = False):
    return await execute(core.workbench_result_response(request, ident, file, changed))


def result_asset(path, names, file):
    return core.media_result_asset(path, names, file, spool.read, library.asset, _output_file, HTTPException)


def _output_file(path, name):
    return core.media_output_path(path, name, spool, HTTPException)


def transcribe_type(filename):
    return core.media_transcribe_type(filename, forms.AUDIO_EXT, TRANSCRIBE_EXTRA)


def result_bytes(path):
    return stream(core.workbench_result_bytes(path))


finished_file = core.workbench_finished_file


@router.post("/jobs/{ident}/result/{file}/send", status_code=201)
async def send_result(ident: str, file: int, body: ResultDestination, request: Request):
    return await execute(core.workbench_publish_result(request, ident, file, body))


@router.post("/jobs/{ident}/result/{file}/transcribe", status_code=202)
async def transcribe(ident: str, file: int, request: Request):
    return await execute(core.workbench_transcribe_result(request, ident, file))


_archive = core.workbench_archive_chunks
