"""Small filesystem protocol shared by the app and its single media worker."""
import json
import os
import re
import tempfile
from pathlib import Path

IDENT = re.compile(r"[0-9a-f]{32}")
ACTIVE = {"uploading", "queued", "running"}
UPLOAD_MAX = 1024 ** 3
LIBRARY_MAX = 50 * 1024 ** 3
OUTPUT_MAX = 2 * UPLOAD_MAX
# The single worker can use additional free space. Queued jobs reserve only staging and working space.
WORK_RESERVE = OUTPUT_MAX
DISK_FLOOR = 2 * UPLOAD_MAX
COOKIE_MAX = 1 << 20
UPLOAD_IDLE = 30 * 60
TTL = 24 * 3600


def root():
    value = os.environ.get("STUDIO_MEDIA_WORKBENCH")
    return Path(value) if value else None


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


def reservation(path, phase):
    if phase == "uploading":
        # A replacement is staged before the existing input is moved out of the way.
        job = read(path / "job.json", {})
        inputs = (2 * UPLOAD_MAX - usage(path / "inputs")[1] if job.get("edit") else
                  2 * COOKIE_MAX if (job.get("download") or {}).get("cookies") else 0)
        return max(0, inputs) + WORK_RESERVE
    return max(0, WORK_RESERVE - usage(path / "output", path / "home", path / "run")[1])
