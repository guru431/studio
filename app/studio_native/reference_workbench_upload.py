"""Проверка загрузки медиа и состояния очереди перед выдачей результатов."""
from .reference_media_completion import result_archive
from .reference_media_staging import media_ready, media_result_paths, media_start_error
from .reference_worker_control import media_retry_manifest, media_retry_plan
from .reference_worker_recovery import worker_stop_jobs
from .reference_workbench_jobs import media_proxy_policy, media_result_file, media_verify_job


def _reject(error, status, code, message):
    raise error(status, {"code": code, "message": message})


def _active(path, error):
    if (path / "cancel").exists():
        _reject(error, 409, "media_state", "Задание остановлено")


def media_job_policy(token, check, spool, metadata, proxy, kind, settings):
    if not check(token):
        raise ValueError("inactive owner")
    path = spool.root() / token
    return media_proxy_policy(path, spool.status(path), metadata, proxy, kind, settings)


def media_check_worker(spool, now, error):
    path = spool.root()
    worker = spool.read(path / "worker.json", {}) if path else {}
    if not media_ready(worker, now()):
        _reject(error, 503, "media_worker", "Обработчик медиа на сервере недоступен")
    return path, worker


def media_owner_job(spool, ident, uid, metadata, error):
    result = media_verify_job(spool.root(), ident, uid, spool, metadata)
    if result is None:
        _reject(error, 404, "not_found", "Задание не найдено")
    return result


def media_signal_stop(uid, purge, spool, broker, clear):
    path = spool.root()
    if path is None:
        return
    worker_stop_jobs(spool.jobs(path), uid, purge, spool, broker)
    if purge:
        clear(path, uid)


def media_retry_folder(folder, request, spool, owned, error):
    if not folder.exists():
        return None
    if (folder / "status.json").exists():
        _, next_job = owned(request, folder.name)
        if spool.status(folder).get("state") != "uploading":
            return next_job
    _reject(error, 409, "media_state", "Продолжение загрузки уже готовится")


def media_retry_stage(path, uid, original, body, worker, entries, server, adapters, error):
    queue, read, now = adapters
    options, refusal = media_retry_plan(original, body, worker, server)
    if refusal:
        _reject(error, *refusal)
    queue(path.parent, uid)
    records = read(path / "downloaded.json", [])
    return media_retry_manifest(original, uid, path.name, options, records, entries, now())


def media_upload_chunk(budget, chunk, path, temp, usage, error):
    if not budget.accept(chunk):
        _reject(error, 413, "media_size", "Превышен предел размера исходных файлов")
    _active(path, error)
    if not budget.fits(usage(temp.parent).free):
        _reject(error, 507, "media_space", "Недостаточно места для обработки медиа")


def media_finish_upload(path, temp, target, utime, error):
    _active(path, error)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp.replace(target)
    utime(path / "status.json", None)


def media_close_upload(path, temp, staged, write):
    temp.unlink(missing_ok=True)
    staged.discard(path)
    if (path / "cancel").exists():
        write(path / "status.json", {"state": "cancelled"})


def media_start_job(path, job, spool, uploading, files, error):
    if spool.status(path).get("state") in {"queued", "running", "done"}:
        return
    uploading(path)
    _active(path, error)
    refused = media_start_error(job, files, (path / "cookies.txt").is_file)
    if refused:
        _reject(error, *refused)
    spool.write(path / "status.json", {"state": "queued"})


def media_selection_paths(names, changes, assets, indexed, job, path, adapters):
    local, asset, error = adapters
    selected = result_archive(names, changes, assets, indexed)
    if selected is None:
        _reject(error, 404, "empty", "Нет новых файлов")
    if not selected:
        _reject(error, 404, "empty", "Файл не найден")
    return media_result_paths(selected, job, path, local, asset, assets is not None)


def media_verify_outputs(entries):
    return all(asset.is_file() for _, asset, _ in entries)


def media_output_path(path, name, spool, error):
    try:
        output = spool.work(path).resolve() / "output"
        target = output / spool.relative_name(name)
        with spool.open_regular(target):
            return target
    except (OSError, ValueError):
        _reject(error, 404, "not_found", "Файл не найден")


def media_result_asset(path, names, index, read, asset, output, error):
    result = media_result_file(path, names, index, read, asset, output)
    if result is None:
        _reject(error, 404, "not_found", "Файл не найден")
    return result
