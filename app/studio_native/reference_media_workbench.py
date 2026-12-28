"""Входные данные задания «Медиа», публикация и передача результата."""
from pathlib import PurePosixPath

from .reference_inputs import library_path
from .reference_media_control import media_sources, media_limits
from .reference_media_index import media_disposition


def library_source_list(files, maximum):
    if not files:
        raise ValueError(422, "media_input", "В выбранных папках нет файлов")
    if len(files) > maximum:
        raise ValueError(413, "media_files", "В редактор можно добавить до 100 файлов из хранилища")
    return media_sources(files)


def library_change_name(action, name, ids):
    if action == "mkdir":
        if "/" in name or not library_path(name.strip()):
            raise ValueError(422, "name", "Недопустимое имя файла или папки")
    elif not ids:
        raise ValueError(422, "empty", "Выберите файлы")
    return name.strip()


def library_response(name, preview, types):
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if preview:
        mime = types.get(PurePosixPath(name).suffix.lower())
        if not mime:
            return None
        return dict(media_type=mime, content_disposition_type="inline", filename=name,
                    headers={**headers, "Content-Security-Policy": "sandbox; default-src 'none'"})
    return dict(media_type="application/octet-stream", headers={**headers, "Content-Disposition": media_disposition(name)})


def media_transcribe_type(name, audio, extra):
    ext = PurePosixPath(name).suffix.lower()
    return audio.get(ext) or extra.get(ext)


def media_confirm(download, confirmed, environment):
    values = [environment.get(key, "") for key in ("STUDIO_PLAYLIST_MAX_ITEMS", "STUDIO_CLIP_MAX_SECONDS",
                                                   "STUDIO_PLAYLIST_CONFIRM_ITEMS", "STUDIO_VIDEO_CONFIRM_SECONDS")]
    reason = media_limits(download, confirmed, values)
    if reason == "playlist":
        return 422, reason, "Задайте диапазон в пределах лимита плейлиста"
    if reason == "clip":
        return 422, reason, "Задайте фрагмент в пределах лимита длительности"
    if reason == "media_confirm":
        return 409, reason, "Задание достигло порога подтверждения. Начать загрузку?"


def media_resume_error(options, worker, server):
    if options["proxy"] == "configured" and server() is None:
        return 409, "media_proxy", "Прокси не настроен на сервере"
    if options.get("translate") and not worker["versions"].get("vot"):
        return 409, "media_vot", "AI-перевод аудио недоступен на сервере"


def media_required_input(job):
    if job["kind"] == "edit" and not job.get("sources"):
        return "files"
    if job["kind"] == "download" and job["download"]["cookies"]:
        return "cookies"


def media_upload_limit(maximum, file_max, count, replacing, sizes):
    if count >= file_max and not replacing:
        return None
    return maximum - sum(sizes)


def media_result_name_at(names, index):
    if index is not None and 0 <= index < len(names):
        return PurePosixPath(names[index]).name


def media_release_cache(cache, worker, tool, now, latest):
    if latest is not None:
        cache[tool] = (now, latest)
    else:
        previous = cache.get(tool)
        if not previous or now - previous[0] >= 300:
            return None
        latest = previous[1]
    return {"installed": worker["versions"][tool], "latest": latest}


def media_chat_record(item_id, chat_id, uid, name, mime, size, mid, now):
    return ("INSERT INTO chat_media(id, chat_id, user_id, name, mime, size, media_id, created)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (item_id, chat_id, uid, name, mime, size, mid, now),
            {"id": item_id, "name": name, "media_id": mid})
