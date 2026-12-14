"""Small filesystem protocol shared by the app and its single media worker."""
import errno
import json
import os
import re
import shutil
import tempfile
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
    if (path / "external").is_file():
        return storage(path.parent) / "jobs" / path.name
    return path


def prepare(path):
    if storage(path.parent) != path.parent:
        (path / "external").touch()
    (work(path) / "inputs").mkdir(mode=0o700, parents=True)


def remove_job(path):
    data = work(path)
    if data != path and data.exists():
        shutil.rmtree(data)
    shutil.rmtree(path)


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write(path, value):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(value, stream, ensure_ascii=True)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def jobs(spool):
    return (path for path in spool.iterdir() if IDENT.fullmatch(path.name) and path.is_dir())


def status(path):
    return read(path / "status.json", {})


def files(directory):
    if directory.is_dir():
        for file in directory.rglob("*"):
            if file.is_file() and not file.is_symlink():
                yield file


def usage(*directories):
    sizes = []
    for directory in directories:
        for file in files(directory):
            try:
                sizes.append(file.stat().st_size)
            except FileNotFoundError:
                continue
    return len(sizes), sum(sizes)


def reservation(active):
    # Uploads can overlap. Only one job at a time writes its output.
    inputs = 0
    working = 0
    for path, phase in active:
        if phase == "uploading":
            job = read(path / "job.json", {})
            if job.get("edit"):
                inputs += max(0, 2 * UPLOAD_MAX - usage(work(path) / "inputs")[1])
            elif (job.get("download") or {}).get("cookies"):
                inputs += 2 * COOKIE_MAX
        elif phase == "running":
            working = usage(work(path) / "output", work(path) / "home")[1]
    return inputs + max(0, WORK_RESERVE - working)
