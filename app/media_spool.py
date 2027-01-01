"""Small filesystem protocol shared by the app and its single media worker."""
import errno
import os
import re
import shutil
from pathlib import Path

from studio_native import core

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


# Large files use the mounted data disk. Sockets and manifests stay local.
root = core.spool_control_root
storage = core.spool_data_root
relative_name = core.spool_relative
# Open each component without following links and keep the verified file descriptor.
open_regular = core.spool_open
read = core.spool_read_file
write = core.spool_write_file
status = core.spool_job_status
files = core.WorkerFiles


def work(path):
    # Jobs staged before the upgrade retain their original location.
    return core.spool_workspace(path, storage)


def prepare(path):
    core.spool_prepare(path, storage, work)


def remove_job(path):
    core.spool_remove_job(path, work, shutil.rmtree)


def jobs(spool):
    return iter(core.worker_job_folders(spool))


def usage(*directories):
    return core.worker_tree_usage(directories)


def reservation(active):
    return core.worker_reservations(active, read, work, usage, UPLOAD_MAX, COOKIE_MAX, WORK_RESERVE)
