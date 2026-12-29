"""Persistent per-account Media folders with a local index and separate content storage.

Only opaque IDs address files on disk. Moving folders changes the index, so a job's
result links and an editor's selection survive a move. Tools never see this directory.
"""
import threading
from weakref import WeakValueDictionary
import uuid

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
    return core.library_file_path(root, uid, ident, directory, spool.storage)


def read(root, uid):
    return spool.read(directory(root, uid) / "index.json", {})


def usage(entries):
    return core.library_usage(entries, spool.LIBRARY_MAX)


def entry(entries, ident, *, folder=False):
    return core.library_item(entries, ident, folder)


def asset(root, uid, ident):
    return core.library_file_asset(root, uid, ident, read, file_path)


def source_files(entries, ids):
    """Expand folders in path order, retaining the order of explicitly selected files."""
    return core.library_sources(entries, ids)


def children(entries, parent="", *, legacy_dir=None):
    return core.library_folder(entries, parent, legacy_dir, spool.LIBRARY_MAX)


def create(entries, name, size, created):
    return core.library_create(entries, uuid.uuid4().hex, name, size, created)


def publish(path, job, names, *, snapshots=None, downloads=None):
    """Commit a batch before dropping staging links. Never copy a previous job."""
    return core.library_publish_job(path, job, names, snapshots, downloads)


def selected(entries, ids):
    """Only siblings can be selected together. Include descendants once for ZIP and delete."""
    try:
        return core.library_selected(entries, ids)
    except ValueError:
        raise Conflict() from None


def change(root, uid, action, ids=(), parent="", name=""):
    return core.library_update(root, uid, action, ids, parent, name)


def purge(root, uid):
    core.library_erase(root, uid)
