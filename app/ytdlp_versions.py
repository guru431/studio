"""Select only pre-approved, read-only builds. Never let the downloader replace itself."""
import hashlib
import os
from pathlib import Path
import re
import stat
from threading import Lock
import time

DIRECTORY = Path("/opt/studio/video-tools/approved")
INTERVAL = 3600
_lock = Lock()
_next_check = 0.0
_selected = None


def verified(directory):
    manifest = directory / "current.sha256"
    if directory.resolve() != directory or manifest.is_symlink() or manifest.stat().st_size > 256:
        raise ValueError()
    digest = manifest.read_text(encoding="ascii").strip()
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError()
    program = directory / ("yt-dlp-" + digest)
    if program.is_symlink() or not os.access(program, os.X_OK):
        raise ValueError()
    for path in (directory, manifest, program):
        info = path.stat()
        if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError()
        if path != directory and not stat.S_ISREG(info.st_mode):
            raise ValueError()
    if program.stat().st_size > 128 << 20:
        raise ValueError()
    with program.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError()
    return str(program)


def active(default, *, refresh=False):
    global _next_check, _selected
    if os.getenv("STUDIO_YTDLP_UPDATES") != "1":
        return default
    with _lock:
        now = time.monotonic()
        if refresh or now >= _next_check:
            try:
                _selected = verified(DIRECTORY)
            except (OSError, ValueError):
                _selected = None
            _next_check = now + INTERVAL
        return _selected or default


def extraction_error(message):
    return "Unable to extract" in message or "Unsupported URL" in message
