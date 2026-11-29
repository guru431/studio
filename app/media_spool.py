"""Small filesystem protocol shared by the app and its single media worker."""
import json
import os
import re
import tempfile
from pathlib import Path

IDENT = re.compile(r"[0-9a-f]{32}")
ACTIVE = {"uploading", "queued", "running"}
UPLOAD_MAX = 1024 ** 3
OUTPUT_MAX = 2 * UPLOAD_MAX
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
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=True)
            stream.close()
            temp.replace(path)
        finally:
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
