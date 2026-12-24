"""Authenticated forms, staged uploads and private results for the Media section."""
import asyncio
import os
import re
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
import media_progress
import media_proxy
import media_spool as spool
import my_files
import operations
import presets
import security
import state
import transcripts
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
    def setting(name):
        return os.environ.get("STUDIO_MEDIA_" + name, "").strip()

    return {"remote": setting("TRANSCODE_URL"), "remote_key": setting("TRANSCODE_KEY"),
            "asr": setting("ASR_URL"), "asr_key": setting("ASR_KEY"), "asr_pin": setting("ASR_PIN")}


def _job_metadata(path, job=None):
    if job is None:
        if path in JOB_POLICIES:
            return JOB_POLICIES[path]
        job = spool.read(path / "job.json", {})
    if not job:
        return {}
    metadata = {k: job[k] for k in ("owner", "kind", "proxy_sealed") if k in job}
    metadata["edit"] = {k: bool((job.get("edit") or {}).get(k)) for k in ("asr", "remote")}
    download = job.get("download") or {}
    metadata["download"] = {"proxy": download.get("proxy"), "fallback_routes": bool(download.get("fallback_routes"))}
    if len(JOB_POLICIES) >= 256 and path not in JOB_POLICIES:
        del JOB_POLICIES[next(iter(JOB_POLICIES))]
    JOB_POLICIES[path] = metadata
    return metadata


def _job_allowed(token):
    if not spool.IDENT.fullmatch(token):
        return False
    path = spool.root() / token
    job = _job_metadata(path)
    return not (path / "cancel").exists() and state.DB.execute(
        "SELECT 1 FROM users WHERE id = ? AND disabled = 0", (job.get("owner"),)).fetchone() is not None


def _policy(token):
    if not _job_allowed(token):
        raise ValueError("inactive owner")
    path = spool.root() / token
    status = spool.status(path)
    if status.get("state") != "running":
        raise ValueError("inactive job")
    job = _job_metadata(path)
    if job.get("kind") == "download":
        mode = job["download"]["proxy"]
        if job["download"].get("fallback_routes") and status.get("route") in ("configured", "direct"):
            mode = status["route"]
        if mode == "configured":
            proxy = media_proxy.server()
            if proxy is None:
                raise ValueError("proxy settings")
            return None, proxy, {}
        if mode in {"custom", "personal"}:
            sealed = media_proxy.personal_sealed(job["owner"]) if mode == "personal" else job.get("proxy_sealed", "").encode("ascii")
            proxy = media_proxy.unseal(sealed) if sealed else None
            if not proxy:
                raise ValueError("proxy settings")
            return None, media_broker.Proxy(proxy), {}
        return None, "", {}
    settings = config()
    edit = job.get("edit") or {}
    if edit.get("asr"):
        endpoints = settings["asr"].split()
        service = {key: settings[key] for key in ("asr", "asr_key", "asr_pin")}
    elif edit.get("remote"):
        endpoints = [settings["remote"]]
        service = {key: settings[key] for key in ("remote", "remote_key")}
    else:
        endpoints, service = [], {}
    allowed = set()
    for url in filter(None, endpoints):
        _, host, port = media_broker.target(url, None)
        allowed.add((host, port))
    return allowed, "", service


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
    path = spool.root()
    worker = spool.read(path / "worker.json", {}) if path else {}
    if not worker or time.time() - worker["seen"] > 20 or not worker.get("ready"):
        fail(503, "media_worker", "Обработчик медиа на сервере недоступен")
    return path, worker


def owned(request, ident):
    root = spool.root()
    if root is not None and spool.IDENT.fullmatch(ident):
        path = root / ident
        job = spool.read(path / "job.json", {})
        if job.get("owner") == _job_metadata(path).get("owner") == request.state.user.id and not (path / "purge").exists():
            return path, job
    fail(404, "not_found", "Задание не найдено")


def stop_user(uid, *, purge=False):
    path = spool.root()
    if path is None:
        return
    for folder in spool.jobs(path):
        try:
            if (spool.read(folder / "job.json", {}).get("owner") == uid
                    and (purge or spool.status(folder).get("state") in spool.ACTIVE)):
                (folder / "cancel").touch()
                if BROKER is not None:
                    BROKER.cancel(folder.name)
                if purge:
                    (folder / "purge").touch()
        except FileNotFoundError:
            continue
    if purge:
        library.purge(path, uid)


def relative(name):
    parts = name.split("/")
    if (len(name) > 480 or len(parts) > 12 or any(
            not part or part.startswith(".") or len(part.encode("utf-8", "replace")) > 190
            or re.search(r'[\x00-\x1f\x7f\\:*?"<>|\ud800-\udfff]', part) for part in parts)):
        fail(422, "name", "Недопустимое имя файла или папки")
    return PurePosixPath(name)


def continuation(path):
    return path.with_name(uuid.uuid5(uuid.NAMESPACE_URL, "studio:media:resume:" + path.name).hex)


def describe(path, job, *, details=False, offset=0):
    info = spool.status(path)
    result = {"id": path.name, "kind": job["kind"], "created": job["created"],
              "destination": job.get("destination", ""),
              **{key: info[key] for key in ("state", "progress", "file_progress", "reason", "retry", "disk_free") if key in info}}
    if result.get("state") in spool.ACTIVE and (path / "cancel").exists():
        result["state"] = "stopping"
    if info.get("transfers"):
        result["name"] = info["transfers"][-1]["name"]
    if details:
        result["command"] = info.get("command", "")
        result["transfers"] = info.get("transfers", [])
        if job["kind"] == "download" and info.get("state") in spool.ACTIVE:
            urls = (job.get("download") or {}).get("urls", [])
            result["waiting"] = max(0, len(urls) - info.get("item", 0) - bool(result["transfers"]))
        files = spool.read(path / "files.json", info.get("files", []))
        result["files"] = files[offset:offset + 100]
        assets = spool.read(path / "assets.json")
        if assets is not None:
            entries = library.read(path.parent, job["owner"])
            result["assets"] = [key if key in entries else None for key in assets[offset:offset + 100]]
        result["offset"] = offset
        changes = spool.read(path / "changes.json", [])
        result["changes"] = changes[offset:offset + 100]
        # Как при скачивании архива, без явной отметки inherited файл входит в результат.
        inherited = changes[:len(files)].count("inherited")
        if inherited:
            result["changed_count"] = len(files) - inherited
        result["transcribable"] = [i for i, name in enumerate(result["files"], offset) if transcribe_type(name)]
        result["file_count"] = len(files)
        result["archive"] = bool(info.get("archive"))
        if job.get("download") and result.get("state") in spool.INTERRUPTED:
            result["resume"] = {"cookies": job["download"].get("cookies", False),
                                "untracked_files": bool(files and not (path / "downloaded.json").is_file())}
            next_path = continuation(path)
            if (next_path / "status.json").is_file() and not (next_path / "purge").exists():
                result["resume"]["job_id"] = next_path.name
        try:
            with spool.open_regular(path / "log.txt") as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 32768))
                result["log"] = stream.read(32768).decode("utf-8", "replace")
        except OSError:
            result["log"] = ""
        if (job["kind"] == "download" and result.get("reason") == "empty"
                and media_progress.YOUTUBE_LOGIN.search(result["log"])):
            result["reason"] = "youtube_login"
    return result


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
    return {"ready": bool(worker.get("ready") and time.time() - worker["seen"] <= 20),
            "versions": worker.get("versions", {}), "gpu": worker.get("gpu", []),
            "remote": bool(settings["remote"] and settings["remote_key"]),
            "asr": bool(settings["asr"] and settings["asr_key"]), "proxy": proxy is not None,
            "proxy_address": media_proxy.address(proxy.url) if proxy else None,
            "upload_max": spool.UPLOAD_MAX}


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
    state.DB.execute("DELETE FROM settings WHERE key=?", (f"youtube_cookies:{request.state.user.id}",))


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


def library_preview_type(name):
    return LIBRARY_PREVIEW_TYPES.get(PurePosixPath(name).suffix.lower())


@router.get("/library")
async def browse(request: Request, parent: str = "", source: list[str] = Query(default=[], max_length=SOURCE_MAX)):
    if spool.root() is None and not parent and not source:
        return {"available": False}
    root, uid = library_root(), request.state.user.id
    try:
        entries = await asyncio.to_thread(library.read, root, uid)
        if source:
            files = await asyncio.to_thread(library.source_files, entries, source)
            if not files:
                fail(422, "media_input", "В выбранных папках нет файлов")
            if len(files) > SOURCE_MAX:
                fail(413, "media_files", "В редактор можно добавить до 100 файлов из хранилища")
            return {"items": [{"id": key, "name": PurePosixPath(item["path"]).name, "path": item["path"], "size": item["size"]}
                              for key, item in files.items()]}
        data = await asyncio.to_thread(library.children, entries, parent, legacy_dir=library.directory(root, uid))
        for item in data["items"]:
            if item["size"] is not None and (mime := library_preview_type(item["name"])):
                item["preview"] = mime
        disk = await asyncio.to_thread(shutil.disk_usage, spool.storage(root))
        return {**data, "disk_free": disk.free, "disk_floor": spool.DISK_FLOOR}
    except KeyError:
        fail(404, "not_found", "Папка не найдена")


@router.post("/library")
async def change_library(request: Request, body: LibraryChange):
    uid = request.state.user.id
    operations.check(uid)
    if body.action == "mkdir":
        if "/" in body.name:
            fail(422, "name", "Недопустимое имя файла или папки")
        relative(body.name.strip())
    elif not body.ids:
        fail(422, "empty", "Выберите файлы")
    try:
        ident = await asyncio.to_thread(library.change, library_root(), uid, body.action, body.ids,
                                        body.parent, body.name.strip())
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
        batch = library.selected(entries, item)
        parent = entries[item[0]]["path"].rpartition("/")[0]
    except (KeyError, library.Conflict):
        fail(404, "not_found", "Файл не найден")
    files = [(row["path"].removeprefix(parent + "/" if parent else "") + ("/" if row["size"] is None else ""),
              None if row["size"] is None else library.file_path(root, uid, key), row["created"]) for key, row in batch.items()]
    return StreamingResponse(_archive(request, files), media_type="application/zip",
                             headers={"Cache-Control": "private, no-store",
                                      "Content-Disposition": media.disposition("media.zip")})


@router.get("/library/{ident}")
async def download_asset(ident: str, request: Request, preview: bool = False):
    try:
        target, name = await asyncio.to_thread(library.asset, library_root(), request.state.user.id, ident)
    except KeyError:
        fail(404, "not_found", "Файл не найден")
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if preview:
        mime = library_preview_type(name)
        if not mime:
            fail(415, "preview", "Предпросмотр недоступен")
        return FileResponse(target, media_type=mime, content_disposition_type="inline", filename=name,
                            headers={**headers, "Content-Security-Policy": "sandbox; default-src 'none'"})
    return FileResponse(target, media_type="application/octet-stream",
                        headers={**headers, "Content-Disposition": media.disposition(name)})


@router.get("/jobs")
async def list_jobs(request: Request):
    items = []
    path = spool.root()
    if path is not None:
        for folder in spool.jobs(path):
            job = spool.read(folder / "job.json", {})
            if job.get("owner") == request.state.user.id and not (folder / "purge").exists():
                items.append(describe(folder, job))
    return {"items": sorted(items, key=lambda item: item["created"], reverse=True)}


@router.get("/updates/{kind}")
async def updates(kind: Literal["download", "edit"]):
    _, worker = root()
    tool = "yt-dlp" if kind == "download" else "ffmpeg"
    previous = RELEASES.get(tool)
    if previous and clock.NOW() - previous[0] < 300:
        return {"installed": worker["versions"][tool], "latest": previous[1]}
    try:
        if tool == "yt-dlp":
            response = await state.HTTP.get("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest",
                                            timeout=8, follow_redirects=False)
            response.raise_for_status()
            latest = response.json()["tag_name"]
        else:
            response = await state.HTTP.get("https://ffmpeg.org/download.html", timeout=8, follow_redirects=False)
            response.raise_for_status()
            match = re.search(r'<h[23][^>]*>FFmpeg (\d+\.\d+(?:\.\d+)?)\b', response.text)
            latest = match[1] if match else ""
        if not re.fullmatch(r"v?\d+(?:\.\d+){1,3}", latest):
            raise ValueError("version")
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        fail(502, "media_updates", "Не удалось проверить обновления")
    RELEASES[tool] = (clock.NOW(), latest)
    return {"installed": worker["versions"][tool], "latest": latest}


async def check_library(request, path, sources=()):
    uid = request.state.user.id
    entries = await asyncio.to_thread(library.read, path, uid)
    auth.recheck(request)
    operations.check(uid)
    if not library.usage(entries)["free"]:
        fail(507, "media_quota", "Хранилище Медиа заполнено. Освободите место и повторите задание.")
    if any(key not in entries or entries[key]["size"] is None for key in sources):
        fail(404, "not_found", "Файл не найден")
    return entries


def check_queue(path, uid, inputs=0):
    # Staging and start run on this event loop. An in-flight upload owns its reservation.
    for folder in spool.jobs(path):
        status_file = folder / "status.json"
        if folder in STAGED or spool.status(folder).get("state") != "uploading":
            continue
        try:
            if time.time() - status_file.stat().st_mtime > spool.UPLOAD_IDLE:
                (folder / "cancel").touch()
                spool.write(status_file, {"state": "cancelled"})
        except FileNotFoundError:
            continue
    active = [(folder, phase) for folder in spool.jobs(path)
              if (phase := spool.status(folder).get("state")) in spool.ACTIVE]
    if len(active) >= 8 or sum(spool.read(folder / "job.json", {}).get("owner") == uid for folder, _ in active) >= 3:
        fail(409, "media_queue", "Очередь медиа заполнена")
    # URL jobs only queue metadata. The single worker monitors the disk during processing.
    needed = spool.DISK_FLOOR + (spool.reservation(active) + inputs if inputs else 0)
    free = shutil.disk_usage(spool.storage(path)).free
    if free < needed:
        raise HTTPException(507, {"code": "media_space", "message": "Недостаточно места для обработки медиа",
                                  "disk_free": free, "required": needed})


def stage(folder, job, *, phase="uploading"):
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        fail(409, "media_state", "Задание уже готовится")
    try:
        spool.prepare(folder)
        if (job.get("download") or {}).get("saved_cookies"):
            saved = media_proxy.youtube_cookies(job["owner"])
            if not saved:
                fail(422, "cookies", "Сначала сохраните личные cookies YouTube")
            (folder / "cookies.txt").write_text(saved, encoding="utf-8", newline="\n")
        spool.write(folder / "job.json", job)
        spool.write(folder / "status.json", {"state": phase})
    except BaseException as error:
        spool.remove_job(folder)
        if isinstance(error, OSError) and error.errno in spool.SPACE_ERRORS:
            fail(507, "media_space", "Недостаточно места для обработки медиа")
        raise
    _job_metadata(folder, job)
    return describe(folder, job)


def limits(download, confirmed):
    if not download or download.get("metadata_only"):
        return
    from media_options import _seconds

    def setting(key):
        raw = os.getenv(key, "")
        return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 8 else 0

    urls = download["urls"]
    count = len(urls)
    unbounded = False
    if download.get("playlist_items"):
        items = [list(map(int, item.split("-"))) for item in download["playlist_items"].split(",")]
        count *= sum(pair[-1]-pair[0]+1 for pair in items)
    elif download.get("playlist_end"):
        count *= download["playlist_end"] - (download.get("playlist_start") or 1) + 1
    elif (download.get("full_playlist") or download.get("playlist_start")
          or any("/playlist" in url or "list=" in url for url in urls)):
        unbounded = True
    maximum = setting("STUDIO_PLAYLIST_MAX_ITEMS")
    if maximum and (count > maximum or unbounded):
        fail(422, "playlist", "Задайте диапазон в пределах лимита плейлиста")
    duration = None
    if download.get("trim_end"):
        duration = _seconds(download["trim_end"]) - _seconds(download.get("trim_start") or "00-00-00")
    clip = setting("STUDIO_CLIP_MAX_SECONDS")
    if clip and (duration is None or duration > clip):
        fail(422, "clip", "Задайте фрагмент в пределах лимита длительности")
    amount = setting("STUDIO_PLAYLIST_CONFIRM_ITEMS")
    seconds = setting("STUDIO_VIDEO_CONFIRM_SECONDS")
    if not confirmed and ((amount and (unbounded or count >= amount)) or
                          (seconds and (duration is None or duration >= seconds))):
        fail(409, "media_confirm", "Задание достигло порога подтверждения. Начать загрузку?")


@router.post("/jobs", status_code=201)
async def new_job(body: NewJob, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    path, worker = root()
    settings = config()
    if body.download and body.download.translate and not worker["versions"].get("vot"):
        fail(409, "media_vot", "AI-перевод аудио недоступен на сервере")
    if body.edit:
        if body.edit.asr and not (settings["asr"] and settings["asr_key"]):
            fail(409, "media_asr", "Распознавание речи не настроено на сервере")
        if body.edit.remote and not body.edit.asr and not (settings["remote"] and settings["remote_key"]):
            fail(409, "media_transcode", "Сервер конвертации не настроен")
    if body.destination:
        relative(body.destination)
    if body.kind in {"download", "edit"}:
        await check_library(request, path, body.sources)
    check_queue(path, uid, 2 * spool.UPLOAD_MAX if body.edit and (not body.sources or body.library_audio) else 0)
    job = {**body.model_dump(mode="json"), "owner": uid, "created": time.time()}
    if download := job["download"]:
        limits(download, request.headers.get("x-studio-confirmed") == "1")
        proxy_url = download.pop("proxy_url")
        proxy = download["proxy"]
        if proxy == "default":
            personal = media_proxy.personal_sealed(uid)
            if personal:
                download["proxy"] = "personal"
            else:
                download["proxy"] = "configured" if media_proxy.server() else "direct"
        elif proxy == "configured" and media_proxy.server() is None:
            fail(409, "media_proxy", "Прокси не настроен на сервере")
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
    if folder.exists():
        if not (folder / "status.json").exists():
            fail(409, "media_state", "Продолжение загрузки уже готовится")
        _, next_job = owned(request, folder.name)
        if spool.status(folder).get("state") == "uploading":
            fail(409, "media_state", "Продолжение загрузки уже готовится")
        return describe(folder, next_job, details=True)
    options = dict(original["download"])
    limits(options, request.headers.get("x-studio-confirmed") == "1")
    options["cookies"] = options.get("cookies", False) or body.cookies
    if options["cookies"]:
        options.pop("saved_cookies", None)
    if body.direct:
        options["proxy"] = "direct"
    if options["proxy"] == "configured" and media_proxy.server() is None:
        fail(409, "media_proxy", "Прокси не настроен на сервере")
    if options.get("translate") and not worker["versions"].get("vot"):
        fail(409, "media_vot", "AI-перевод аудио недоступен на сервере")
    check_queue(parent, uid)
    completed = {(index, video): asset for index, video, asset in
                 original.get("completed", []) + spool.read(path / "downloaded.json", []) if asset in entries}
    job = {"kind": "download", "owner": uid, "destination": original.get("destination", ""),
           "created": time.time(), "download": options, "previous": path.name,
           "completed": [[index, video, asset] for (index, video), asset in completed.items()]}
    if options["proxy"] == "custom":
        job["proxy_sealed"] = original["proxy_sealed"]
    return stage(folder, job, phase="uploading" if options["cookies"] else "queued")


def uploading(path):
    if spool.status(path).get("state") != "uploading" or path in STAGED:
        fail(409, "media_state", "Файлы этого задания уже приняты или загружаются")


@router.put("/jobs/{ident}/input", status_code=204)
async def upload(ident: str, request: Request):
    uid = request.state.user.id
    operations.check(uid)
    path, job = owned(request, ident)
    uploading(path)
    if job["kind"] == "edit":
        target = spool.work(path) / "inputs" / relative(unquote(request.headers.get("x-studio-filename", "")))
        have = list(spool.files(spool.work(path) / "inputs"))
        if len(have) >= FILE_MAX and not target.exists():
            fail(413, "media_files", "Слишком много исходных файлов")
        limit = spool.UPLOAD_MAX - sum(item.stat().st_size for item in have if item != target)
    elif job["kind"] == "download" and job["download"]["cookies"]:
        target, limit = path / "cookies.txt", spool.COOKIE_MAX
    else:
        fail(422, "media_input", "Этому заданию не нужны исходные файлы")
    STAGED.add(path)
    temp = (spool.work(path) if job["kind"] == "edit" else path) / ".upload"
    try:
        size = 0
        with temp.open("xb") as stream:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    fail(413, "media_size", "Превышен предел размера исходных файлов")
                if (path / "cancel").exists():
                    fail(409, "media_state", "Задание остановлено")
                if shutil.disk_usage(temp.parent).free < (spool.DISK_FLOOR if job["kind"] == "edit" else limit) + len(chunk):
                    fail(507, "media_space", "Недостаточно места для обработки медиа")
                if chunk:
                    await asyncio.to_thread(stream.write, chunk)
                    os.utime(path / "status.json", None)
        if size == 0:
            fail(422, "media_input", "Пустой файл")
        auth.recheck(request)
        operations.check(uid)
        if (path / "cancel").exists():
            fail(409, "media_state", "Задание остановлено")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp.replace(target)
        os.utime(path / "status.json", None)
    except OSError as error:
        if error.errno in spool.SPACE_ERRORS:
            fail(507, "media_space", "Недостаточно места для обработки медиа")
        raise HTTPException(503, forms.STORAGE) from None
    finally:
        temp.unlink(missing_ok=True)
        STAGED.discard(path)
        if (path / "cancel").exists():
            spool.write(path / "status.json", {"state": "cancelled"})
    return Response(status_code=204)


@router.post("/jobs/{ident}/start")
async def start(ident: str, request: Request):
    operations.check(request.state.user.id)
    path, job = owned(request, ident)
    if spool.status(path).get("state") in {"queued", "running", "done"}:
        return describe(path, job)
    uploading(path)
    if (path / "cancel").exists():
        fail(409, "media_state", "Задание остановлено")
    if job["kind"] == "edit" and not job.get("sources") and not any(spool.files(spool.work(path) / "inputs")):
        fail(422, "media_input", "Загрузите исходные файлы")
    if job["kind"] == "download" and job["download"]["cookies"] and not (path / "cookies.txt").is_file():
        fail(422, "media_input", "Загрузите файл cookies")
    spool.write(path / "status.json", {"state": "queued"})
    return describe(path, job)


@router.get("/jobs/{ident}")
async def get_job(ident: str, request: Request, offset: int = 0):
    path, job = owned(request, ident)
    return describe(path, job, details=True, offset=max(0, offset))


@router.delete("/jobs/{ident}", status_code=204)
async def stop(ident: str, request: Request, uploading_only: bool = False):
    path, _ = owned(request, ident)
    if uploading_only and spool.status(path).get("state") != "uploading":
        return Response(status_code=204)
    if spool.status(path).get("state") in spool.ACTIVE:
        (path / "cancel").touch()
        if BROKER is not None:
            BROKER.cancel(ident)
        if spool.status(path).get("state") in {"queued", "uploading"} and path not in STAGED:
            spool.write(path / "status.json", {"state": "cancelled"})
    return Response(status_code=204)


@router.get("/jobs/{ident}/result")
async def result(ident: str, request: Request, file: int | None = None, changed: bool = False):
    path, job = owned(request, ident)
    info = spool.status(path)
    if info.get("state") not in {"done", "failed", "cancelled"}:
        fail(409, "media_state", "Задание ещё выполняется")
    names = spool.read(path / "files.json", [])
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if file is None and names:
        if changed:
            changes = spool.read(path / "changes.json", [])
            names = [name for i, name in enumerate(names) if i >= len(changes) or changes[i] != "inherited"]
            if not names:
                fail(404, "empty", "Нет новых файлов")
        assets = spool.read(path / "assets.json")
        if assets is None:
            entries = [(name, _output_file(path, name), job["created"]) for name in names]
        else:
            indexed = library.read(path.parent, job["owner"])
            chosen = set(names)
            entries = [(name, library.file_path(path.parent, job["owner"], key), job["created"]) for name, key in
                       zip(spool.read(path / "files.json"), assets) if key in indexed and name in chosen]
            if not entries:
                fail(404, "empty", "Файл не найден")
        if not await asyncio.to_thread(lambda: all(asset.is_file() for _, asset, _ in entries)):
            fail(409, "missing", "Файл результата уже недоступен")
        return StreamingResponse(_archive(request, entries),
                                 media_type="application/zip",
                                 headers={**headers, "Content-Disposition": media.disposition("media.zip")})
    target, filename = await asyncio.to_thread(result_asset, path, names, file)
    with spool.open_regular(target) as stream:
        size = os.fstat(stream.fileno()).st_size
    headers.update({"Accept-Ranges": "bytes", "Content-Disposition": media.disposition(filename)})
    return media.ranged_file(target, size, "application/octet-stream", request, headers,
                             lambda: lock_policy.stream_live(request.state.digest, job["owner"], {"media"}),
                             opener=spool.open_regular)


def result_asset(path, names, file):
    if file is None or not 0 <= file < len(names):
        fail(404, "not_found", "Файл не найден")
    filename = PurePosixPath(names[file]).name
    assets = spool.read(path / "assets.json")
    if assets is not None:
        try:
            return library.asset(path.parent, spool.read(path / "job.json")["owner"], assets[file])
        except (IndexError, KeyError):
            fail(404, "not_found", "Файл не найден")
    return _output_file(path, names[file]), filename


def _output_file(path, name):
    try:
        output = spool.work(path).resolve() / "output"
        target = output / spool.relative_name(name)
        with spool.open_regular(target):
            return target
    except (OSError, ValueError):
        fail(404, "not_found", "Файл не найден")


def transcribe_type(filename):
    ext = PurePosixPath(filename).suffix.lower()
    return forms.AUDIO_EXT.get(ext) or TRANSCRIBE_EXTRA.get(ext)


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
        saved = state.DB.execute("SELECT size FROM media WHERE id = ? AND user_id = ?", (mid, uid)).fetchone()
        if saved is None:
            fail(404, "not_found", "Файл не найден")
        size = saved[0]
        item_id = uuid.uuid4().hex
        state.DB.execute("INSERT INTO chat_media(id, chat_id, user_id, name, mime, size, media_id, created)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (item_id, body.id, uid, name, mime, size, mid, clock.NOW()))
        return {"id": item_id, "name": name, "media_id": mid}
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
