"""Per-item yt-dlp and FFmpeg progress. No parsing of localized file names or size units."""
import os
import re
from pathlib import Path

import media_spool
from studio_native import core

START = core.START
STEP = core.STEP
DONE = core.DONE
YOUTUBE_LOGIN = re.compile(r"^ERROR: \[youtube(?::tab)?\][^\r\n]*Sign in to confirm you[’']re not a bot", re.I | re.M)


def arguments(path):
    return core.progress_args((path / ".merge-progress").as_posix())


class Tracker:
    def __init__(self, path, status):
        self.path = path / ".merge-progress"
        self.progress = core.TransferProgress(status)
        self.rows = self.progress.rows
        self.finished = {}
        self.track = None

    @property
    def current(self):
        return self.progress.current

    def begin(self, name, split=False, duration=0):
        self.progress.begin(name, split, duration)

    def accept(self, line, index, total):
        handled, reset, completed = self.progress.accept(line, index, total, self.track)
        if reset:
            self.path.unlink(missing_ok=True)
        if completed:
            filename, archive = completed
            # yt-dlp can emit after_move for a name it has already downloaded with --no-overwrites.
            self.finished.setdefault(Path(filename), (index, archive) if archive else None)
        return handled

    def merging(self, index, total):
        if not self.current or "merge" not in self.current or not self.progress.duration:
            return
        try:
            with media_spool.open_regular(self.path) as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 2048))
                data = stream.read(2048)
        except OSError:
            return
        self.progress.merging(data, index, total)
