"""Входы медиатеки, архивы, допуск заданий, выбор согласованной версии утилиты."""
from datetime import datetime
from .reference_agent_json import json_decode
from .reference_disk_archive import archive_ids
from .reference_media_control import media_capabilities, media_release, media_unavailable
from .reference_media_index import media_disposition
from .reference_media_inventory import media_range
from .reference_media_records import media_archive_entries, media_archive_expire, media_archive_get
from .reference_media_runner import media_source_status
from .reference_media_workbench import library_change_name, library_response, media_release_cache
from .reference_workbench_upload import media_finish_upload, media_retry_folder


def media_share_row(uid, ident, remote, output, local, video):
    row = remote(uid, ident)
    if row is None:
        return local(uid, ident)
    return output(row, with_chain=False) if video else output(row)


def document_pdf_layers(data, scans, worker, pages, threshold):
    if worker.enabled():
        operation = "pdf_scan_pages" if scans else "pdf_layer_pages"
        return [tuple(page) for page in worker.run(operation, [("source.pdf", data)])]
    if scans:
        return pages(data, threshold=threshold, scans=True)
    return pages(data, threshold=threshold)


def speech_part_limit(conn, local, external):
    return local if conn.kind == "srvllm" else external


def media_archive_request(media_ids, maximum, archives, now, lifetime, error):
    ids = archive_ids(media_ids, maximum)
    if ids is None:
        raise error(400, {"code": "invalid", "message": "неверный список файлов"})
    created = now()
    media_archive_expire(archives, created, lifetime)
    return ids, created


def media_archive_lookup(archives, uid, token, now, lifetime, error, gone):
    held = media_archive_get(archives, uid, token, now, lifetime)
    if held is None:
        raise error(404, gone)
    return held


def media_archive_plan(rows, directory, uid, zone_for, now):
    entries, assets = media_archive_entries(rows, directory)
    zone = zone_for(uid)
    day = datetime.fromtimestamp(now(), zone).strftime("%Y-%m-%d")
    headers = {"Content-Disposition": media_disposition(f"studio-{day}.zip"),
               "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    return entries, assets, zone, headers


def media_viewer_access(uid, mid, request, sections):
    viewer = request.state.user.id
    return viewer, sections(uid, mid) if uid == viewer else {"chat"}


def media_transfer_plan(request, size, headers):
    status, start, length, fields = media_range(request.headers.get("range"), size)
    return status, start, length, headers | fields


def workbench_tool(default, refresh, enabled, lock, tool, now, options):
    if enabled != "1":
        return default
    with lock:
        return tool.select(default, refresh, now(), *options)


def workbench_broker_socket(root, is_socket):
    if root is None:
        return None
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    socket = root / "egress.sock"
    if socket.exists() and is_socket(socket.stat().st_mode):
        socket.unlink()
    return socket


def workbench_capabilities(spool, config, proxy, now):
    path = spool.root()
    worker = spool.read(path / "worker.json", {}) if path else {}
    settings = config()
    server = proxy.server()
    return media_capabilities(worker, settings, server is not None, proxy.address(server.url) if server else None,
                              spool.UPLOAD_MAX, now())


def workbench_change(body, uid, check, fail):
    check(uid)
    try:
        return library_change_name(body.action, body.name, body.ids)
    except ValueError as exc:
        fail(*exc.args)
        raise


def workbench_file_response(name, preview, types, fail):
    fields = library_response(name, preview, types)
    if fields is None:
        fail(415, "preview", "Предпросмотр недоступен")
    return fields


def workbench_release_check(cache, worker, kind, now):
    tool = "yt-dlp" if kind == "download" else "ffmpeg"
    url = ("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest" if tool == "yt-dlp"
           else "https://ffmpeg.org/download.html")
    return tool, url, media_release_cache(cache, worker, tool, now, None)


def workbench_release_reply(response, tool):
    response.raise_for_status()
    latest = json_decode(response.content)["tag_name"] if tool == "yt-dlp" else response.text
    return media_release(latest, tool == "ffmpeg")


def workbench_library_access(request, uid, entries, sources, actions, fail):
    recheck, check, usage = actions
    recheck(request)
    check(uid)
    if error := media_source_status(entries, sources, usage(entries)["free"]):
        fail(*error)
    return entries


def workbench_check_job(body, worker, settings, relative, fail):
    if error := media_unavailable(body, worker, settings):
        fail(*error)
    if body.destination:
        relative(body.destination)
    return body.kind in {"download", "edit"}


def workbench_continuation(request, ident, owned, continuation, spool, error):
    path, original = owned(request, ident)
    folder = continuation(path)
    return path, original, folder, media_retry_folder(folder, request, spool, owned, error)


def workbench_finish_input(request, uid, size, paths, actions, fail, error):
    if size == 0:
        fail(422, "media_input", "Пустой файл")
    recheck, check, utime = actions
    recheck(request)
    check(uid)
    media_finish_upload(*paths, utime, error)
