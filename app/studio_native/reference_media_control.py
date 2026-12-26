"""Настройки запуска медиа, ограничения и версии инструментов."""
from pathlib import PurePosixPath
import re
import shlex

from .reference_downloads import download_limit


def media_capabilities(worker, settings, proxy, address, upload_max, now):
    return {"ready": bool(worker.get("ready") and now - worker["seen"] <= 20),
            "versions": worker.get("versions", {}), "gpu": worker.get("gpu", []),
            "remote": bool(settings["remote"] and settings["remote_key"]),
            "asr": bool(settings["asr"] and settings["asr_key"]), "proxy": proxy,
            "proxy_address": address,
            "upload_max": upload_max}


def media_sources(files):
    return {"items": [{"id": key, "name": PurePosixPath(item["path"]).name, "path": item["path"], "size": item["size"]}
                      for key, item in files.items()]}


def media_previews(items, types):
    for item in items:
        if item["size"] is not None and (mime := types.get(PurePosixPath(item["name"]).suffix.lower())):
            item["preview"] = mime


def media_release(value, ffmpeg):
    if ffmpeg:
        match = re.search(r'<h[23][^>]*>FFmpeg (\d+\.\d+(?:\.\d+)?)\b', value)
        value = match[1] if match else ""
    if not re.fullmatch(r"v?\d+(?:\.\d+){1,3}", value):
        raise ValueError("version")
    return value


def media_limits(download, confirmed, values):
    return download_limit(download, confirmed,
                          *(int(s) if s.isascii() and s.isdigit() and len(s) <= 8 else 0 for s in values))


def media_unavailable(body, worker, settings):
    if body.download and body.download.translate and not worker["versions"].get("vot"):
        return (409, "media_vot", "AI-перевод аудио недоступен на сервере")
    if body.edit:
        if body.edit.asr and not (settings["asr"] and settings["asr_key"]):
            return (409, "media_asr", "Распознавание речи не настроено на сервере")
        if body.edit.remote and not body.edit.asr and not (settings["remote"] and settings["remote_key"]):
            return (409, "media_transcode", "Сервер конвертации не настроен")


def resume_options(original, cookies, direct):
    options = dict(original["download"])
    options["cookies"] = options.get("cookies", False) or cookies
    if options["cookies"]:
        options.pop("saved_cookies", None)
    if direct:
        options["proxy"] = "direct"
    return options


def resume_job(original, uid, previous, options, completed, now):
    job = {"kind": "download", "owner": uid, "destination": original.get("destination", ""),
           "created": now, "download": options, "previous": previous,
           "completed": completed}
    if options["proxy"] == "custom":
        job["proxy_sealed"] = original["proxy_sealed"]
    return job


def download_script(ytdlp_bin, flags, overrides):
    return ('#!/bin/sh\nif [ -n "$STUDIO_DOWNLOAD_ARCHIVE" ]; then\n'
            '    set -- --download-archive "$STUDIO_DOWNLOAD_ARCHIVE" "$@"\nfi\n'
            'if [ -n "$STUDIO_YOUTUBE_LOGIN" ]; then\n'
            '    set -- --cookies "$STUDIO_YOUTUBE_LOGIN" "$@"\nfi\n'
            'exec "${STUDIO_VERIFIED_YTDLP:-' + ytdlp_bin + '}" ' + shlex.join(flags) +
            ' "$@" ' + shlex.join(overrides) + '\n')


def converter_script(ffmpeg_bin, command_path):
    return ('#!/bin/bash\nargs=()\nrecord=false\nfor arg in "$@"; do\n'
            '  if [[ "$arg" == -i ]]; then args+=(-protocol_whitelist file,pipe); fi\n'
            '  if [[ "$arg" == -progress || "$arg" == -y ]]; then record=true; fi\n'
            '  args+=("$arg")\ndone\n' +
            'if $record; then printf "%q " ffmpeg "${args[@]}" > ' +
            shlex.quote(command_path) + '; fi\n'
            'exec ' + shlex.quote(ffmpeg_bin) + ' "${args[@]}"\n')


def worker_environment(base, home, deno, proxy, storage):
    env = {**base, "HOME": home, "TMPDIR": home, "DENO_DIR": deno}
    if proxy:
        env.update(http_proxy=proxy, https_proxy=proxy, HTTP_PROXY=proxy, HTTPS_PROXY=proxy, ALL_PROXY=proxy,
                   NODE_USE_ENV_PROXY="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    if storage:
        env["STUDIO_MEDIA_DATA"] = storage
    return env


def worker_services(services):
    return {key: services[field] for key, field in (
        ("TRANSCODE_URL", "remote"), ("TRANSCODE_API_KEY", "remote_key"), ("ASR_URL", "asr"),
        ("ASR_API_KEY", "asr_key"), ("ASR_PIN", "asr_pin")) if services.get(field)}


def track_inputs(mode, count, suffix):
    pair = mode in {"mix", "replace", "add", "mux_subs", "burn_subs"}
    if mode == "join":
        if not 2 <= count <= 50:
            raise ValueError("input count")
    elif count != (2 if pair else 1):
        raise ValueError("input count")
    ext = ""
    if mode in ("mux_subs", "burn_subs"):
        ext = suffix.lower()
        if ext not in (".srt", ".vtt", ".ass"):
            raise ValueError("subtitle format")
    return ext


def output_files(candidates):
    return sorted((file for file, parts in candidates if not any(part.startswith(".") for part in parts)
                   and not file.name.endswith((".part", ".ytdl", ".tmp", ".part-frag"))), key=str)


def worker_limit(files, size, work_files, work_size, max_files, reserve, available):
    if files + work_files > max_files or work_size > reserve:
        return "size"
    if size > 2 * available:
        return "quota"
    return ""


def download_failure(login, error, status):
    if login:
        return "youtube_login"
    return error or ("network" if "retry" in status else "empty")
