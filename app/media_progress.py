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
    return ["--no-simulate", "--progress", "--newline", "--no-color",
            "--print", "before_dl:" + START + "%(duration|0)s %(requested_formats.1.format_id|-)s %(title)j",
            "--progress-template", "download:" + STEP + "%(info.vcodec|-)s %(info.acodec|-)s "
            "%(progress.status)s %(progress._percent_str)s",
            "--print", "after_move:" + DONE + "%(filepath)j\t%(extractor_key|)j\t%(id|)j", "--no-quiet",
            "--postprocessor-args", 'Merger+ffmpeg_o:-progress "' + (path / ".merge-progress").as_posix() + '"']


class Tracker:
    def __init__(self, path, status):
        self.path = path / ".merge-progress"
        self.status = status
        self.rows = status.setdefault("transfers", [])
        self.finished = {}
        self.current = None
        self.duration = 0
        self.track = None

    def begin(self, name, split=False, duration=0):
        self.current = {"name": name[:240], **({"audio": 0, "video": 0, "merge": 0} if split else {"file": 0})}
        self.rows.append(self.current)
        self.duration = duration
        self.status.pop("retry", None)

    def update(self, phase, percent, index, total):
        self.current[phase] = min(100, max(0, percent))
        values = [n for key, n in self.current.items() if key != "name"]
        value = sum(values) / len(values)
        self.status["file_progress"] = round(value, 1)
        self.status["progress"] = round((index * 100 + value) / total, 1)
        self.status.pop("retry", None)

    def accept(self, line, index, total):
        if self.track is not None:
            if not self.duration:
                self.duration = core.track_duration(line, self.track.get("start"), self.track.get("length")) or 0
            if (value := core.track_percent(line, self.duration)) is not None:
                self.update("file", value, index, total)
                return True
        event = core.download_event(line)
        if event is None:
            return False
        if event[0] == "begin":
            _, title, split, duration = event
            self.path.unlink(missing_ok=True)
            self.begin(title, split, duration)
            self.update("video" if split else "file", 0, index, total)
            return True
        if event[0] == "step":
            _, phase, value = event
            if not self.current:
                self.begin("")
            if value is not None:
                self.update("file" if "file" in self.current else phase, value, index, total)
            return True
        if event[0] == "done":
            _, filename, archive = event
            # yt-dlp can emit after_move for a name it has already downloaded with --no-overwrites.
            self.finished.setdefault(Path(filename), (index, archive) if archive else None)
            if self.current:
                for key in self.current.keys() - {"name"}:
                    self.update(key, 100, index, total)
                self.current = None
            return True
        if event[0] == "retry":
            self.status["retry"] = list(event[1:])
        else:
            _, name, value = event
            if not self.current or (name and self.current["name"] != name):
                self.begin(name)
            if "file" in self.current:
                self.update("file", value, index, total)
        return False

    def merging(self, index, total):
        if not self.current or "merge" not in self.current or not self.duration:
            return
        try:
            with media_spool.open_regular(self.path) as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 2048))
                data = stream.read(2048)
        except OSError:
            return
        if (value := core.merge_percent(data, self.duration)) is not None:
            self.update("merge", value, index, total)
