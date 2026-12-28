"""Файлы, ход команд и их завершение в медиаворкере."""
from .reference_audio_pipeline import audio_copy
from .reference_media_completion import finish_media
from .reference_media_control import worker_environment
from .reference_media_runner import worker_begin, worker_needs, worker_secrets
from .reference_worker_control import worker_track
from .reference_worker_recovery import worker_expired
from .reference_worker_schedule import worker_retry


def audio_source_copy(src, dst, remaining):
    with src.open("rb") as original, dst.open("wb") as target:
        return audio_copy(original.read, target.write, remaining)


def audio_worker_result(path, destination, opener, maximum, error):
    with opener(path) as source, destination.open("wb") as target:
        if audio_copy(source.read, target.write, maximum) is None:
            raise error()


def spool_workspace(path, storage):
    if (path / "external").is_file():
        return storage(path.parent) / "jobs" / path.name
    return path


def spool_prepare(path, storage, work):
    if storage(path.parent) != path.parent:
        (path / "external").touch()
    (work(path) / "inputs").mkdir(mode=0o700, parents=True)


def spool_remove_job(path, work, rmtree):
    data = work(path)
    if data != path and data.exists():
        rmtree(data)
    rmtree(path)


def worker_new_state(job, path, spool, tracker, now):
    job.path = path
    job.data = spool.work(path)
    job.status = {"state": "running", "progress": 0}
    job.tracker = tracker(path / "run", job.status)
    job.available = spool.LIBRARY_MAX
    job.start = now()
    job.last_save = 0
    job.secrets = []
    job.log_bytes = 0
    job.youtube_login = False
    job.download_error = ""


def worker_open_job(directory, job):
    kind, services, broker = worker_needs(job)
    (directory / "output").mkdir(mode=0o700)
    home = directory / "home"
    home.mkdir(mode=0o700)
    return kind, services, broker, home


def worker_path_env(job, base, home, proxy, storage):
    return worker_environment(base, str(home), str(home / "deno"), proxy,
                              str(storage(job.path.parent)) if job.data != job.path else "")


def worker_quota(job, entries, library):
    job.available = library.usage(entries)["free"]
    if not job.available:
        job.status["reason"] = "quota"
        raise library.Full()


def worker_step(job, reader, index, count, now, schedule):
    if reader.done():
        reader.result()
    job.tracker.merging(index, count)
    if now() - job.last_save >= 0.5:
        job.save()
        job.last_save = now()
    return schedule.poll(now(), (job.path / "cancel").exists())


def worker_edit_commands(job, options, services, edit, first):
    job.secrets = worker_secrets(services)
    commands = edit(job.path, options, services)
    worker_track(job.tracker, options, first)
    return commands


def worker_command_env(job, data, kind, env, extra, archives, index):
    job.status["item"] = index
    if (job.path / "cancel").exists():
        return None
    command = worker_begin(job, env, extra, archives, index)
    if kind == "download" and data["download"].get("fallback_routes"):
        job.save()
    return command


def worker_repeat_command(job, action, env, extra, binary, updated):
    retry, binary = worker_retry(job, action, env, extra, binary, updated, str(job.path / "run" / "cookies.txt"))
    if retry and action not in ("refresh", "cookies"):
        job.save()
    return retry, binary


def worker_finish_job(job, files, failed, reason, spool, rmtree, now):
    if not files:
        rmtree(job.data / "output", ignore_errors=True)
    spool.write(job.path / "files.json", files)
    finish_media(job.status, job.tracker.rows, files, failed, reason, now())
    job.save()


def worker_expire_audio(directory, now, lifetime, rmtree):
    for folder in worker_expired(directory.glob("job-*"), now, lifetime):
        rmtree(folder, ignore_errors=True)


def worker_restore_library(path, job, status, snapshots, read, library):
    try:
        names = read(path / "files.json", status.get("files", []))
        library.publish(path, job, names, snapshots=snapshots)
        return True
    except (OSError, library.Conflict):
        return False


def worker_cancel_staged(path, work, rmtree):
    (path / "cookies.txt").unlink(missing_ok=True)
    rmtree(work(path) / "inputs", ignore_errors=True)
