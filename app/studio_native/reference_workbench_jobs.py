"""Допуск заданий, файлы монтажной комнаты, карточки и решения при отмене."""
from .reference_audio_wire import audio_job_plan
from .reference_broker_policy import broker_service_policy
from .reference_downloads import download_page, download_view
from .reference_media_retry import media_admission
from .reference_media_runner import media_job_log, media_job_space, media_resume_info
from .reference_media_staging import media_active, media_download_proxy, media_owned
from .reference_media_workbench import media_chat_record, media_result_name_at, media_upload_limit
from .reference_worker_control import media_idle_uploads


def media_verify_job(root, ident, uid, spool, metadata):
    if root is not None and spool.IDENT.fullmatch(ident):
        path = root / ident
        job = spool.read(path / "job.json", {})
        if media_owned(job, metadata(path), uid) and not (path / "purge").exists():
            return path, job


def media_proxy_policy(path, status, metadata, proxy, proxy_type, settings):
    if status.get("state") != "running":
        raise ValueError("inactive job")
    job = metadata(path)
    if job.get("kind") == "download":
        target = media_download_proxy(job, status, proxy.server, proxy.personal_sealed, proxy.unseal, proxy_type)
        return None, target, {}
    return broker_service_policy(job, settings())


def media_job_view(path, job, details, offset, spool, adapters):
    read_library, media_type, continuation, read_log = adapters
    info = spool.status(path)
    cancelled = info.get("state") in spool.ACTIVE and (path / "cancel").exists()
    result = download_view(path.name, job, info, spool.ACTIVE, cancelled, details)
    if details:
        files = spool.read(path / "files.json", info.get("files", []))
        assets = spool.read(path / "assets.json")
        entries = read_library(path.parent, job["owner"]) if assets is not None else None
        changes = spool.read(path / "changes.json", [])
        download_page(result, info, files, assets, entries, offset, changes, media_type)
        if job.get("download") and result.get("state") in spool.INTERRUPTED:
            untracked = bool(files and not (path / "downloaded.json").is_file())
            following = continuation(path)
            ready = (following / "status.json").is_file() and not (following / "purge").exists()
            result["resume"] = media_resume_info(job, untracked, following.name if ready else None)
        media_job_log(result, job["kind"], read_log(path))
    return result


def media_check_queue(path, uid, inputs, spool, staged, adapters):
    age, cancel, storage = adapters
    media_idle_uploads(spool.jobs(path), staged, spool.status, age, spool.UPLOAD_IDLE, cancel)
    active = media_active(spool.jobs(path), spool.status, spool.ACTIVE)
    owners = (spool.read(folder / "job.json", {}).get("owner") for folder, _ in active)
    if media_admission(active, owners, uid):
        return 409, {"code": "media_queue", "message": "Очередь медиа заполнена"}
    reserve = spool.reservation(active) if inputs else 0
    free = storage(spool.storage(path)).free
    if error := media_job_space(spool.DISK_FLOOR, reserve, inputs, free):
        return 507, error


def media_upload_plan(path, job, spool, file_max, filename, fail):
    if job["kind"] == "edit":
        work = spool.work(path)
        target = work / "inputs" / filename()
        have = list(spool.files(work / "inputs"))
        limit = media_upload_limit(spool.UPLOAD_MAX, file_max, len(have), len(have) >= file_max and target.exists(),
                                   (item.stat().st_size for item in have if item != target))
        if limit is None:
            fail(413, "media_files", "Слишком много исходных файлов")
        return target, work / ".upload", limit, spool.DISK_FLOOR
    if job["kind"] == "download" and job["download"]["cookies"]:
        return path / "cookies.txt", path / ".upload", spool.COOKIE_MAX, spool.COOKIE_MAX
    fail(422, "media_input", "Этому заданию не нужны исходные файлы")


def media_stop_job(path, uploading_only, staged, spool, broker):
    if uploading_only and spool.status(path).get("state") != "uploading":
        return
    if spool.status(path).get("state") in spool.ACTIVE:
        (path / "cancel").touch()
        if broker is not None:
            broker.cancel(path.name)
        if spool.status(path).get("state") in {"queued", "uploading"} and path not in staged:
            spool.write(path / "status.json", {"state": "cancelled"})


def media_result_file(path, names, index, read, asset, output):
    filename = media_result_name_at(names, index)
    if filename is None:
        return None
    ids = read(path / "assets.json")
    if ids is not None:
        try:
            return asset(path.parent, read(path / "job.json")["owner"], ids[index])
        except (IndexError, KeyError):
            return None
    return output(path, names[index]), filename


def media_chat_save(db, uid, chat, mid, fields, new_id, now):
    row = db.execute("SELECT size FROM media WHERE id = ? AND user_id = ?", (mid, uid)).fetchone()
    if row is not None:
        sql, params, item = media_chat_record(new_id().hex, chat, uid, *fields, row[0], mid, now())
        db.execute(sql, params)
        return item


def audio_stage_files(path, sources, count_max, size_max, copy, error):
    if not sources or len(sources) > count_max or sum(p.stat().st_size for p in sources) > size_max:
        raise error()
    remaining = size_max
    for index, source in enumerate(sources):
        remaining = copy(source, path / str(index), remaining)
        if remaining is None:
            raise error()


def audio_worker_job(root, message, types, maximum):
    plan = audio_job_plan(root, message, types, maximum)
    folder, _, sources, _, _ = plan
    if folder != folder.resolve() or not folder.is_dir():
        raise ValueError("audio directory")
    if any(source.is_symlink() or not source.is_file() for source in sources):
        raise ValueError("audio input")
    return plan
