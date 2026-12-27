"""План запуска медиаворкера и состояние скачиваний."""
from .reference_inputs import download_profile
from .reference_media_completion import service_urls
from .reference_worker import worker_output, youtube_login


def worker_tools(restricted, versions, scripts, intel):
    return {"ready": restricted and bool(versions["ffmpeg"] and versions["yt-dlp"] and scripts),
            "versions": versions, "gpu": ["intel"] if intel else []}


def worker_download_commands(urls, runner, config, launcher, subtitles, verified):
    command = ["/bin/bash", runner, "--config", config]
    if subtitles:
        command.append("--subs")
    extra = {"YTDLP_BIN": launcher}
    if verified:
        extra["VOT_BIN"] = verified
    return [command + [url] for url in urls], extra


def worker_reuse(original, job):
    return original.get("owner") == job["owner"] and download_profile(original) == download_profile(job)


def worker_needs(data):
    kind = data["kind"]
    edit = data.get("edit") or {}
    service = bool(kind.endswith("edit") and (edit.get("asr") or edit.get("remote")))
    return kind, service, kind == "download" or service


def worker_job_services(counts, proxy, key):
    services = service_urls(counts, proxy)
    return {**services, **{kind + "_key": key for kind in services}}


def worker_secrets(services):
    return [value for key, value in services.items() if key.endswith("_key") and value]


def worker_command(data, paths):
    line = data.decode("utf-8", "replace").strip()
    if line:
        for path in paths:
            line = line.replace(path + "/", "")
        return line


def worker_begin(job, env, extra, archives, index):
    command_env = {**env, **extra}
    if index in archives:
        command_env["STUDIO_DOWNLOAD_ARCHIVE"] = archives[index]
    job.youtube_login = False
    job.download_error = ""
    job.status.pop("route", None)
    return command_env


def worker_event(job, line, paths, event):
    output = worker_output(line, paths, job.secrets, event, job.log_bytes)
    if "reason" in output:
        job.status["reason"] = output["reason"]
    if output.get("youtube_login"):
        job.youtube_login = True
    if "download_error" in output:
        job.download_error = output["download_error"]
    if "command" in output:
        job.status["command"] = output["command"]
    return output.get("reason") == "space", output.get("data")


def media_resume_info(job, untracked, next_id):
    resume = {"cookies": job["download"].get("cookies", False), "untracked_files": untracked}
    if next_id:
        resume["job_id"] = next_id
    return resume


def media_job_log(result, kind, data):
    result["log"] = data.decode("utf-8", "replace")
    if kind == "download" and result.get("reason") == "empty" and youtube_login(result["log"]):
        result["reason"] = "youtube_login"


def media_source_status(entries, sources, free):
    if not free:
        return 507, "media_quota", "Хранилище Медиа заполнено. Освободите место и повторите задание."
    if any(key not in entries or entries[key]["size"] is None for key in sources):
        return 404, "not_found", "Файл не найден"


def media_proxy_mode(download, uid, personal, server):
    proxy_url = download.pop("proxy_url")
    proxy = download["proxy"]
    if proxy == "default":
        if personal(uid):
            download["proxy"] = "personal"
        else:
            download["proxy"] = "configured" if server() else "direct"
    elif proxy == "configured" and server() is None:
        raise ValueError("Прокси не настроен на сервере")
    return proxy_url


def media_job_inputs(body, maximum):
    return 2 * maximum if body.edit and (not body.sources or body.library_audio) else 0


def media_job_page(items):
    return {"items": sorted(items, key=lambda item: item["created"], reverse=True)}


def media_job_space(floor, reserve, inputs, free):
    needed = floor + (reserve + inputs if inputs else 0)
    if free < needed:
        return {"code": "media_space", "message": "Недостаточно места для обработки медиа",
                "disk_free": free, "required": needed}
