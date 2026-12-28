"""Select only pre-approved, read-only builds. Never let the downloader replace itself."""
import os
from pathlib import Path
from threading import Lock
import time

from studio_native import core

DIRECTORY = Path("/opt/studio/video-tools/approved")
INTERVAL = 3600
_lock = Lock()
_tool = core.ApprovedTool()


def verified(directory):
    manifest = directory / "current.sha256"
    if directory.resolve() != directory or manifest.is_symlink() or manifest.stat().st_size > 256:
        raise ValueError()
    digest = core.approved_digest(manifest.read_text(encoding="ascii"))
    program = directory / ("yt-dlp-" + digest)
    if program.is_symlink() or not os.access(program, os.X_OK):
        raise ValueError()
    metadata = [path.stat() for path in (directory, manifest, program)]
    if not core.approved_files(metadata, metadata[-1].st_size):
        raise ValueError()
    with program.open("rb") as stream:
        if core.stream_sha256(stream, 256 << 10) != digest:
            raise ValueError()
    return str(program)


def active(default, *, refresh=False):
    if os.getenv("STUDIO_YTDLP_UPDATES") != "1":
        return default
    with _lock:
        return _tool.select(default, refresh, time.monotonic(), INTERVAL, verified, DIRECTORY)


extraction_error = core.extraction_error
