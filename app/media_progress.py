"""Per-item yt-dlp and FFmpeg progress. No parsing of localized file names or size units."""
from studio_native import core

START = core.START
STEP = core.STEP
DONE = core.DONE


def arguments(path):
    return core.progress_args((path / ".merge-progress").as_posix())


Tracker = core.worker_progress_tracker
