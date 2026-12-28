"""Допуск заданий, структура медиатеки и параметры доступа дочернего процесса."""
from pathlib import Path

from .reference_media import library_selected
from .reference_media_index import library_archive, library_change, media_disposition
from .reference_media_records import library_item
from .reference_media_retry import broker_route
from .reference_media_workbench import media_required_input


def media_sandbox_rules(work, data, office, document_code, prefix, rights):
    read_file, read, write, work_files = rights
    permissions = {Path("/usr"): read, Path("/etc/fonts"): read, Path("/etc/ld.so.cache"): read_file,
                   Path("/dev/null"): read_file | write, Path("/dev/urandom"): read_file}
    if data is not None:
        permissions.update({work / "run": work_files, data / "output": work_files, data / "home": work_files,
                            data / "inputs": read, work / "config.ini": read_file, work / "yt-dlp": read_file | 1})
        permissions.update({Path("/opt/studio/video-tools"): read, Path("/opt/studio/vot"): read,
                            Path("/etc/ssl"): read, Path("/dev/dri"): read | write})
    else:
        permissions[work] = work_files | ((1 << 9) if office else 0)
        if document_code is not None:
            permissions[document_code] = read
            permissions[Path(prefix)] = read
        if office:
            permissions[Path("/etc/libreoffice/registry/main.xcd")] = read_file
    return permissions


def media_sandbox_command(argv, library, output):
    if len(argv) < 3:
        return None
    work, *command = argv[1:]
    media_tools = command[0] not in {"--document", "--audio"}
    office = command[0] == "--document"
    if not media_tools:
        command = command[1:]
    if command:
        return work, command, media_tools, office, library if media_tools else output


def media_download_proxy(job, status, configured, personal, unseal, proxy):
    mode = broker_route(job, status)
    if mode == "configured":
        target = configured()
        if target is None:
            raise ValueError("proxy settings")
        return target
    if mode in {"custom", "personal"}:
        sealed = personal(job["owner"]) if mode == "personal" else job.get("proxy_sealed", "").encode("ascii")
        target = unseal(sealed) if sealed else None
        if not target:
            raise ValueError("proxy settings")
        return proxy(target)
    return ""


def media_ready(worker, now):
    return bool(worker and now - worker["seen"] <= 20 and worker.get("ready"))


def media_owned(job, policy, uid):
    return job.get("owner") == policy.get("owner") == uid


def media_active(folders, status, active):
    return [(folder, phase) for folder in folders if (phase := status(folder).get("state")) in active]


def media_job_list(folders, uid, read, purged, describe):
    items = []
    for folder in folders:
        job = read(folder / "job.json", {})
        if job.get("owner") == uid and not purged(folder):
            items.append(describe(folder, job))
    return items


def media_start_error(job, have_files, have_cookies):
    required = media_required_input(job)
    if required == "files" and not have_files():
        return 422, "media_input", "Загрузите исходные файлы"
    if required == "cookies" and not have_cookies():
        return 422, "media_input", "Загрузите файл cookies"


def media_result_paths(selected, job, path, local, asset, indexed):
    return [(name, asset(path.parent, job["owner"], key) if indexed else local(path, name), job["created"])
            for name, key in selected]


def media_result_headers(name, archive):
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
    if not archive:
        headers["Accept-Ranges"] = "bytes"
    headers["Content-Disposition"] = media_disposition(name)
    return headers


def library_prefix(entries, parent):
    return library_item(entries, parent, True)["path"] + "/" if parent else ""


def library_edit(entries, action, ids, parent, name, clock, create):
    prefix = library_prefix(entries, parent)
    now = clock()
    batch = None if action == "mkdir" else library_selected(entries, ids)
    old = "" if batch is None else entries[ids[0]]["path"].rpartition("/")[0]
    return library_change(entries, batch, action, parent, prefix, old, name, now, create)


def library_zip(entries, ids, root, uid, file_path):
    batch = library_selected(entries, ids)
    parent = entries[ids[0]]["path"].rpartition("/")[0]
    return [(name, file_path(root, uid, key) if key is not None else None, created)
            for name, key, created in library_archive(batch, parent)]


def library_create(entries, ident, name, size, created):
    entries[ident] = {"path": name, "size": size, "created": created}
    return ident
