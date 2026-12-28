"""Small filesystem protocol shared by the app and its single media worker."""
import errno
import os
import re
import shutil
import uuid
from pathlib import Path

IDENT = re.compile(r"[0-9a-f]{32}")
ACTIVE = {"uploading", "queued", "running"}
INTERRUPTED = {"failed", "cancelled"}
UPLOAD_MAX = 1024 ** 3
LIBRARY_MAX = 50 * 1024 ** 3
OUTPUT_MAX = 2 * UPLOAD_MAX
# The single worker can use additional free space. Queued jobs reserve only staging and working space.
WORK_RESERVE = OUTPUT_MAX
DISK_FLOOR = 2 * UPLOAD_MAX
COOKIE_MAX = 1 << 20
UPLOAD_IDLE = 30 * 60
TTL = 24 * 3600
SPACE_ERRORS = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def root():
    value = os.environ.get("STUDIO_MEDIA_WORKBENCH")
    return Path(value) if value else None


def storage(control):
    """Large files use the mounted data disk. Sockets and manifests stay local."""
    value = os.environ.get("STUDIO_MEDIA_DATA")
    return Path(value) if value else control


def work(path):
    # Jobs staged before the upgrade retain their original location.
    from studio_native import core

    return core.spool_workspace(path, storage)


def prepare(path):
    from studio_native import core

    core.spool_prepare(path, storage, work)


def remove_job(path):
    from studio_native import core

    core.spool_remove_job(path, work, shutil.rmtree)


def relative_name(name):
    from studio_native import core

    return Path(core.media_result_name(name))


def open_regular(path):
    """Open each component without following links and keep the verified file descriptor."""
    from studio_native import core

    return core.spool_open(path)


def read(path, default=None):
    from studio_native import core

    return core.spool_read(path, default, open_regular)


def write(path, value):
    from studio_native import core

    core.spool_write(path, value, uuid.uuid4().hex)


def jobs(spool):
    from studio_native import core

    return iter(core.worker_job_folders(spool))


def status(path):
    return read(path / "status.json", {})


def files(directory):
    from studio_native import core

    return core.WorkerFiles(directory)


def usage(*directories):
    from studio_native import core

    return core.worker_tree_usage(directories)


def reservation(active):
    from studio_native import core

    return core.worker_reservations(active, read, work, usage, UPLOAD_MAX, COOKIE_MAX, WORK_RESERVE)
