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
    return core.approved_program(directory, lambda path: os.access(path, os.X_OK))


def active(default, *, refresh=False):
    if os.getenv("STUDIO_YTDLP_UPDATES") != "1":
        return default
    with _lock:
        return _tool.select(default, refresh, time.monotonic(), INTERVAL, verified, DIRECTORY)


extraction_error = core.extraction_error
