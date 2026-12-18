"""Per-item yt-dlp and FFmpeg progress. No parsing of localized file names or size units."""
import json
import os
import re
from collections import deque
from pathlib import Path

import media_spool

START = "studio:begin "
STEP = "studio:step "
DONE = "studio:done "
PERCENT = re.compile(r"^\s*\[(download|[#. -]+)\]\s*(\d{1,3}(?:\.\d+)?)\s*%\s*(.*)")
RETRY = re.compile(r"Retrying\s*\((\d+)/(\d+)\)", re.I)
DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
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
            if not self.duration and (match := DURATION.search(line)):
                self.duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
                if self.track.get("start"):
                    self.duration -= seconds(self.track["start"])
                if self.track.get("length"):
                    self.duration = min(self.duration, seconds(self.track["length"]))
            if self.duration > 0 and (match := re.fullmatch(r"out_time_us=(\d+)", line)):
                self.update("file", min(99.9, round(int(match[1]) / (self.duration * 10000), 1)), index, total)
                return True
        if line.startswith(START):
            duration, audio, title = line[len(START):].split(" ", 2)
            self.path.unlink(missing_ok=True)
            self.begin(str(json.loads(title)), audio != "-", float(duration))
            self.update("video" if audio != "-" else "file", 0, index, total)
            return True
        if line.startswith(STEP):
            video, _, state, value = line[len(STEP):].split(maxsplit=3)
            if not self.current:
                self.begin("")
            phase = "file" if "file" in self.current else "audio" if video == "none" else "video"
            if state == "finished":
                self.update(phase, 100, index, total)
            elif match := re.search(r"(\d+(?:\.\d+)?)%", value):
                self.update(phase, min(99.9, float(match[1])), index, total)
            return True
        if line.startswith(DONE):
            filename, *identity = map(json.loads, line[len(DONE):].split("\t"))
            archive = None
            if len(identity) == 2:
                extractor, video = identity
                if (isinstance(extractor, str) and re.fullmatch(r"[\w.-]{1,100}", extractor)
                        and isinstance(video, str) and 0 < len(video) <= 1000 and video == video.strip()
                        and not any(ord(char) < 32 for char in video)):
                    archive = (index, f"{extractor.lower()} {video}")
            # yt-dlp can emit after_move for a name it has already downloaded with --no-overwrites.
            self.finished.setdefault(Path(filename), archive)
            if self.current:
                for key in self.current.keys() - {"name"}:
                    self.update(key, 100, index, total)
                self.current = None
            return True
        if retry := RETRY.search(line):
            self.status["retry"] = [int(retry[1]), int(retry[2])]
        elif match := PERCENT.match(line):
            name = "" if match[1] == "download" else match[3].split("  · ")[0]
            if not self.current or (name and self.current["name"] != name):
                self.begin(name)
            if "file" in self.current:
                self.update("file", float(match[2]), index, total)
        return False

    def merging(self, index, total):
        if not self.current or "merge" not in self.current or not self.duration:
            return
        try:
            with media_spool.open_regular(self.path) as stream:
                stream.seek(max(0, os.fstat(stream.fileno()).st_size - 2048))
                lines = deque(stream.read(2048).splitlines(), maxlen=40)
        except OSError:
            return
        for line in reversed(lines):
            if match := re.fullmatch(rb"out_time_us=(\d+)\s*", line):
                self.update("merge", min(99.9, round(int(match[1]) / (self.duration * 10000), 1)), index, total)
                break


def seconds(clock):
    hours, minutes, seconds = map(int, clock.split("-"))
    return hours * 3600 + minutes * 60 + seconds
