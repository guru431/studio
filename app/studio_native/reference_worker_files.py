"""Эталон файловых операций с заданиями и индексом медиатеки."""
import os

from .reference_broker_policy import media_cache_policy
from .reference_library_publication import (
    library_allocate, library_commit_files, library_publication_status, media_stage_records,
)
from .reference_media import library_usage
from .reference_media_runner import worker_command
from .reference_worker_pipeline import worker_copy_stream
from .reference_worker_schedule import worker_cleanup_paths


def worker_metadata(cache, path, job, read):
    if job is None:
        if path in cache:
            return cache[path]
        job = read(path / "job.json", {})
    return media_cache_policy(cache, path, job)


def worker_authorized(token, spool, metadata, db):
    if not spool.IDENT.fullmatch(token):
        return False
    path = spool.root() / token
    job = metadata(path)
    return not (path / "cancel").exists() and db.execute(
        "SELECT 1 FROM users WHERE id = ? AND disabled = 0", (job.get("owner"),)).fetchone() is not None


def worker_stage(folder, job, phase, spool, cookies, fail, cache):
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        fail(409, "media_state", "Задание уже готовится")
    try:
        if not media_stage_records(folder, job, phase, spool, cookies):
            fail(422, "cookies", "Сначала сохраните личные cookies YouTube")
    except BaseException as error:
        spool.remove_job(folder)
        if isinstance(error, OSError) and error.errno in spool.SPACE_ERRORS:
            fail(507, "media_space", "Недостаточно места для обработки медиа")
        raise
    cache(folder, job)


def worker_save(job, spool):
    try:
        with spool.open_regular(job.path / "run" / ".ffmpeg-command") as stream:
            line = worker_command(stream.read(3000), (str(job.path), str(job.data)))
        if line is not None:
            job.status["command"] = line
    except OSError:
        pass
    spool.write(job.path / "status.json", job.status)


def worker_clean_files(path, data, restart, rmtree):
    files, directories = worker_cleanup_paths(path, data, restart)
    for file in files:
        file.unlink(missing_ok=True)
    for directory in directories:
        rmtree(directory, ignore_errors=True)


def worker_resume_file(file, target, remaining, root, control, spool, usage):
    with spool.open_regular(file) as src:
        size = os.fstat(src.fileno()).st_size
        if size > remaining or usage(root).free < size + spool.DISK_FLOOR:
            return 0
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with target.open("xb") as out:
            if worker_copy_stream(src.read, out.write, (control / "purge").exists, None, 0):
                raise OSError()
        return size


def worker_input_file(source, target, cancel, usage, reserve):
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as src, target.open("xb") as dest:
        return worker_copy_stream(src.read, dest.write, cancel.exists, lambda: usage(target.parent).free, reserve)


def library_link(source, target, folder, reserve, io, fallback, no_space):
    link, usage, copy = io
    try:
        link(source, target)
    except OSError as exc:
        if exc.errno not in fallback:
            raise
        if usage(folder).free < source.stat().st_size + reserve:
            raise OSError(no_space, "media storage full") from None
        copy(source, target)


def library_publish_batch(paths, entries, names, prepared, destination, history, created, downloads, io, adapters, limit):
    read, write, replace = io
    status = library_publication_status(paths[0], entries, read)
    if status is not None:
        return status, None
    changes, snapshots, key = history
    previous = snapshots.get(key, {}) if snapshots is not None else {}
    quota = created, None if snapshots is not None else library_usage(entries, limit)["free"]
    ids, copies = library_allocate(entries, names, prepared, destination, (changes, previous), quota, adapters)
    library_commit_files(paths, prepared, names, ids, copies, downloads, (write, replace))
    return None, ids
