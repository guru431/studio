"""Квоты, пропуск просроченных загрузок и сохранение задания медиаворкера."""
from .reference_media_control import resume_job, resume_options, worker_limit
from .reference_media_index import completed_downloads
from .reference_media_runner import media_proxy_mode
from .reference_media_workbench import media_confirm, media_resume_error


def worker_budget(job, output, working, limits, archive, free):
    maximum, reserve, floor = limits
    track = job.tracker.track
    if track and track.get("operation") == "unpack":
        maximum = archive()[0] + 1
    reason = worker_limit(*output, *working, maximum, reserve, job.available)
    if not reason and (available := free()) < floor:
        job.status["disk_free"] = available
        return "space"
    return reason


def worker_failure(status, error, space_errors, now):
    space = isinstance(error, OSError) and error.errno in space_errors
    status.update(state="failed", finished=now, reason="space" if space else "worker")


def worker_waiting(folders, status, cancelled):
    return [path for path in folders if status(path).get("state") == "queued" and not cancelled(path)]


def worker_track(tracker, options, first):
    if options and options.get("operation"):
        tracker.begin(first())
        if options["operation"] != "probe":
            tracker.track = options


def media_idle_uploads(folders, staged, status, age, timeout, cancel):
    for folder in folders:
        if folder in staged or status(folder).get("state") != "uploading":
            continue
        file = folder / "status.json"
        try:
            if age(file) > timeout:
                cancel(folder, file)
        except FileNotFoundError:
            continue


def media_stage_job(job, uid, now, confirmed, environment, personal, server):
    job.update(owner=uid, created=now)
    download = job["download"]
    if download:
        if error := media_confirm(download, confirmed, environment):
            raise ValueError(*error)
        try:
            return media_proxy_mode(download, uid, personal, server)
        except ValueError:
            raise ValueError(409, "media_proxy", "Прокси не настроен на сервере") from None


def media_retry_plan(original, body, worker, server):
    options = resume_options(original, body.cookies, body.direct)
    return options, media_resume_error(options, worker, server)


def media_retry_manifest(original, uid, previous, options, records, entries, now):
    completed = completed_downloads(original.get("completed", []), records, entries)
    job = resume_job(original, uid, previous, options, completed, now)
    return job, "uploading" if options["cookies"] else "queued"
