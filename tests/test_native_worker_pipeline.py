"""Подготовка путей и контроль хода утилит без запуска дочерних процессов."""
from io import BytesIO
from pathlib import Path, PurePosixPath as P
from types import SimpleNamespace

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_worker_progress_command_records_first_completed_item_and_redacts_secrets():
    def exercise(backend):
        resets, status = [], {}
        tracker = backend.WorkerTracker(status, lambda: resets.append(True), lambda: b"out_time_us=20000000\n")
        job = SimpleNamespace(path="work", data="data", status=status, tracker=tracker, log_bytes=0,
                              secrets=["hidden"], download_error="", youtube_login=False)
        backend.worker_line_event(job, b'studio:begin 80 140 "Movie"', 0, 1)
        backend.worker_line_event(job, b"studio:step h264 none finished 100%", 0, 1)
        tracker.merging(0, 1)
        assert tracker.current["merge"] == 25
        backend.worker_line_event(job, b'studio:done "file.mp4"', 0, 1)
        backend.worker_line_event(job, b'studio:done "file.mp4"\t"Youtube"\t"other-id"', 0, 1)
        assert tracker.finished[Path("file.mp4")] is None
        space, data = backend.worker_line_event(job, b"No space left on device data/hidden", 0, 1)
        assert space and b"hidden" not in data and status["reason"] == "space"
        return resets, status, tracker.finished, data

    assert exercise(core) == exercise(reference)


def test_worker_config_versions_source_paths_and_copy_budget():
    config = {"output": {"template": "%(title)s", "name": "папка\nимя"}, "options": {"speed": 0.75, "empty": ""}}
    same("worker_ini", config)
    same("worker_archive_limits", {"STUDIO_ARCHIVE_BYTES": "60", "STUDIO_ARCHIVE_FILES": "999999"})
    for raw in (b"", b"\xff\nmore", b"v" * 170, "Версия\u2028ещё".encode()):
        same("worker_version", raw)
    entries = {"a": {"path": "list/a.webm", "size": 20}, "b": {"path": "list/b.webm", "size": 10}}
    job = {"sources": ["b", "a"], "edit": {"operation": "join"}}
    pairs = same("worker_source_paths", job, entries, P("inputs"))
    assert pairs[0][1] == P("inputs/00-b.webm")
    for name in ("item.part", "item.ytdl", "item.mp4"):
        same("worker_partial_target", P("base"), P("copy"), P("base") / name)
    for backend in (core, reference):
        for cancel, free, expected in ((True, 20, "cancelled"), (False, 13, "space"), (False, 14, "")):
            output = BytesIO()
            status = backend.worker_copy_stream(BytesIO(b"data").read, output.write, lambda: cancel, lambda: free, 10)
            assert status == expected
            assert output.getvalue() == (b"" if expected else b"data")
        with pytest.raises(KeyError):
            backend.worker_source_paths(job, {}, P("inputs"))


def test_worker_history_is_scoped_by_owner_and_profile_and_filters_purged_jobs():
    def exercise(backend):
        paths = [P(name) for name in ("self", "purged", "owner", "profile", "old", "new", "in_progress")]
        job = {"owner": 42, "download": {"reuse": True, "quality": "720"}, "previous": "old"}
        copied, accessed = [], []

        def read(file, default):
            key = file.parent.name
            accessed.append(file)
            if file.name == "job.json":
                if key == "owner":
                    return dict(job, owner=50)
                if key == "profile":
                    return dict(job, download={"quality": "1080"})
                return job
            return [[0, "test", key]]

        def status(folder):
            return dict(state="running" if folder.name == "in_progress" else "done")

        rows = backend.worker_history(paths[0], job, iter(paths), read, status,
                                      lambda p: p.name == "purged", copied.append)
        assert rows == [[0, "test", "old"], [0, "test", "new"]] and copied == [P("old")]
        return accessed

    assert exercise(core) == exercise(reference)
    active = [(P("mix"), "uploading"), (P("cookie"), "uploading"), (P("next"), "queued"), (P("now"), "running")]
    same("worker_reservations", active, lambda p, _: {"edit": 1} if p.parent == P("mix") else {"download": {"cookies": True}},
         lambda root: root, lambda *dirs: (0, len(dirs) * 2), 5, 1, 10)
