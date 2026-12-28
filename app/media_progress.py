"""Per-item yt-dlp and FFmpeg progress. No parsing of localized file names or size units."""
import os

import media_spool
from studio_native import core

START = core.START
STEP = core.STEP
DONE = core.DONE


def arguments(path):
    return core.progress_args((path / ".merge-progress").as_posix())


def Tracker(path, status):
    progress = path / ".merge-progress"

    def tail():
        with media_spool.open_regular(progress) as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - 2048))
            return stream.read(2048)

    return core.WorkerTracker(status, lambda: progress.unlink(missing_ok=True), tail)
