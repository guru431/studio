"""Подготовка, история и учёт хода заданий изолированного воркера."""
import configparser
from io import StringIO
from pathlib import Path

from .reference_inputs import archive_limit, media_reserve, media_targets
from .reference_media import TransferProgress
from .reference_media_inventory import media_result_name
from .reference_media_records import library_item
from .reference_media_runner import worker_event, worker_reuse
from .reference_worker import worker_line


class WorkerTracker:
    def __init__(self, status, reset, tail):
        self.progress = TransferProgress(status)
        self.rows = self.progress.rows
        self.finished = {}
        self.track = None
        self.reset = reset
        self.tail = tail

    @property
    def current(self):
        return self.progress.current

    def begin(self, name, split=False, duration=0):
        self.progress.begin(name, split, duration)

    def accept(self, line, index, total):
        handled, reset, completed = self.progress.accept(line, index, total, self.track)
        if reset:
            self.reset()
        if completed:
            filename, archive = completed
            self.finished.setdefault(Path(filename), (index, archive) if archive else None)
        return handled

    def merging(self, index, total):
        if not self.current or "merge" not in self.current or not self.progress.duration:
            return
        try:
            data = self.tail()
        except OSError:
            return
        self.progress.merging(data, index, total)


def worker_line_event(job, raw, index, total):
    line = worker_line(raw)
    try:
        event = job.tracker.accept(line, index, total)
    except (ValueError, TypeError):
        event = False
    return worker_event(job, line, (str(job.path), str(job.data)), bool(event))


def worker_ini(sections):
    config = configparser.ConfigParser(interpolation=None)
    config.read_dict(sections)
    stream = StringIO()
    config.write(stream)
    return stream.getvalue()


def worker_version(raw):
    lines = raw.decode("utf-8", "replace").splitlines()
    return lines[0][:160] if lines else ""


def worker_archive_limits(env):
    return (archive_limit(env.get("STUDIO_ARCHIVE_FILES", ""), 20000),
            archive_limit(env.get("STUDIO_ARCHIVE_BYTES", ""), 20 << 30))


def worker_history(path, job, folders, read, status, purged, partial):
    completed = list(job.get("completed", []))
    previous = job.get("previous")
    reuse = (job.get("download") or {}).get("reuse")
    if previous or reuse:
        for folder in folders:
            if folder == path or purged(folder) or (not reuse and folder.name != previous):
                continue
            if not worker_reuse(read(folder / "job.json", {}), job):
                continue
            if reuse and status(folder).get("state") in {"failed", "cancelled", "done"}:
                completed.extend(read(folder / "downloaded.json", []))
            if folder.name == previous:
                partial(folder)
    return completed


def worker_partial_target(source, dest, file):
    if file.name.endswith((".part", ".ytdl")):
        return dest / media_result_name(file.relative_to(source).as_posix())


def worker_source_paths(job, entries, inputs):
    ids = job["sources"]
    names = [library_item(entries, key, False)["path"] for key in ids]
    targets = media_targets(names, job.get("edit") or {}, bool(job.get("library_audio")))
    return [(key, inputs / name) for key, name in zip(ids, targets)]


def worker_copy_stream(read, write, cancelled, free, minimum):
    while chunk := read((4 if free else 1) << 20):
        if cancelled():
            return "cancelled"
        if free and free() < minimum + len(chunk):
            return "space"
        write(chunk)
    return ""


def worker_reservations(active, read, work, usage, upload, cookies, reserve):
    def sizes():
        for path, phase in active:
            if phase == "uploading":
                job = read(path / "job.json", {})
                if job.get("edit"):
                    yield "edit", usage(work(path) / "inputs")[1]
                elif (job.get("download") or {}).get("cookies"):
                    yield "cookies", 0
            elif phase == "running":
                root = work(path)
                yield phase, usage(root / "output", root / "home")[1]
    return media_reserve(sizes(), upload, cookies, reserve)
