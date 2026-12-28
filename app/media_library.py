"""Persistent per-account Media folders with a local index and separate content storage.

Only opaque IDs address files on disk. Moving folders changes the index, so a job's
result links and an editor's selection survive a move. Tools never see this directory.
"""
import contextlib
import errno
import os
import shutil
import threading
import tempfile
from weakref import WeakValueDictionary
import time
import uuid
from pathlib import Path, PurePosixPath

import media_spool as spool
from studio_native import core

LOCK = threading.Lock()
WRITERS = WeakValueDictionary()


class Full(Exception):
    pass


class Conflict(Exception):
    pass


def directory(root, uid):
    return root / "library" / str(int(uid))


def file_path(root, uid, ident):
    # Files published before a data mount was configured remain readable in place.
    local = directory(root, uid) / ident
    return local if local.is_file() else directory(spool.storage(root), uid) / ident


def read(root, uid):
    return spool.read(directory(root, uid) / "index.json", {})


@contextlib.contextmanager
def writing(root, uid):
    folder = directory(root, uid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with LOCK:
        local = WRITERS.setdefault(uid, threading.Lock())
    with local, (folder / ".lock").open("a") as lock:
        if os.name == "posix":  # Docker web and worker have separate processes.
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        entries = read(root, uid)

        def remove(key):
            file_path(root, uid, key).unlink(missing_ok=True)

        # После аварии файлы могли быть переименованы до атомарной записи index.json.
        intent = folder / ".publishing.json"
        previous = core.library_start_write(entries, intent, spool.read, remove)
        try:
            yield folder, entries
            spool.write(folder / "index.json", entries)
        except BaseException:
            core.library_after_write(entries, previous, intent, remove, True)
            raise
        core.library_after_write(entries, previous, intent, remove, False)


def usage(entries):
    return core.library_usage(entries, spool.LIBRARY_MAX)


def entry(entries, ident, *, folder=False):
    return core.library_item(entries, ident, folder)


def asset(root, uid, ident):
    item = entry(read(root, uid), ident)
    target = file_path(root, uid, ident)
    if not target.is_file():
        raise KeyError(ident)
    return target, PurePosixPath(item["path"]).name


def source_files(entries, ids):
    """Expand folders in path order, retaining the order of explicitly selected files."""
    return core.library_sources(entries, ids)


def children(entries, parent="", *, legacy_dir=None):
    return core.library_folder(entries, parent, legacy_dir, spool.LIBRARY_MAX)


def create(entries, name, size, created):
    return core.library_create(entries, uuid.uuid4().hex, name, size, created)


def publish(path, job, names, *, snapshots=None, downloads=None):
    """Commit a batch before dropping staging links. Never copy a previous job."""
    uid = job["owner"]
    legacy = snapshots is not None
    changes = spool.read(path / "changes.json", []) if legacy else []
    destination, history = core.library_destination(job, legacy)
    created = job["created"]
    output = spool.work(path) / "output"
    folder = directory(spool.storage(path.parent), uid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".publish-") as temp:
        def copy(source, target):
            try:
                os.link(source, target)
            except OSError as exc:
                if exc.errno not in (errno.EXDEV, errno.EOPNOTSUPP, errno.EPERM):
                    raise
                if shutil.disk_usage(folder).free < source.stat().st_size + spool.DISK_FLOOR:
                    raise OSError(errno.ENOSPC, "media storage full") from None
                shutil.copyfile(source, target)

        prepared = core.library_stage(names, output, Path(temp), legacy, copy)
        with writing(path.parent, uid) as (index_dir, entries):
            status = core.library_publication_status(path, entries, spool.read)
            if status is not None:
                return status
            previous = snapshots.get(history, {}) if legacy else {}
            quota = created, None if legacy else usage(entries)["free"]
            ids, copies = core.library_allocate(entries, names, prepared, destination, (changes, previous), quota,
                                                 (create, Full, Conflict))
            paths = path, folder, index_dir / ".publishing.json"
            core.library_commit_files(paths, prepared, names, ids, copies, downloads, (spool.write, os.replace))
    if legacy:
        snapshots[history] = dict(zip(names, ids))
    shutil.rmtree(output, ignore_errors=True)
    return True


def selected(entries, ids):
    """Only siblings can be selected together. Include descendants once for ZIP and delete."""
    try:
        return core.library_selected(entries, ids)
    except ValueError:
        raise Conflict() from None


def change(root, uid, action, ids=(), parent="", name=""):
    with writing(root, uid) as (_, entries):
        try:
            return core.library_edit(entries, action, ids, parent, name, time.time, create)
        except ValueError:
            if action not in ("mkdir", "move", "delete"):
                raise
            raise Conflict() from None


def purge(root, uid):
    folder = directory(root, uid)
    if folder.is_dir():
        with writing(root, uid) as (_, entries):
            core.library_clear(entries, {folder, directory(spool.storage(root), uid)})
