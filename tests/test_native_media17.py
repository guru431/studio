"""Границы асинхронных операций Rust для документов, звука и медиаворкера."""
import asyncio
from contextlib import nullcontext
from io import BytesIO
import os
import tarfile
from types import SimpleNamespace

import pytest

import media_metadata
import media_spool as spool
import media_unpack
from studio_native import core, execute
import transcripts
import translate
import translate_text


def test_worker_maintenance_waits_for_current_job_and_rechecks_cancel(tmp_path):
    now = [5.0]
    clock = SimpleNamespace(monotonic=lambda: now[0], time=lambda: 500.0)
    maintenance = []
    jobs = []

    def reap(root, startup=False):
        maintenance.append((root, startup))

    class Job:
        def __init__(self, path):
            self.path = path

        async def process(self):
            jobs.append(self.path)

    folders = [tmp_path / (name * 32) for name in "ab"]
    for folder, stamp in zip(folders, [20, 10]):
        folder.mkdir()
        spool.write(folder / "status.json", {"state": "queued"})
        os.utime(folder / "status.json", (stamp, stamp))
    settings = {"STUDIO_YTDLP_UPDATES": "1"}
    env = {"ready": True, "versions": {}}
    queue = core.WorkerSupervisor(tmp_path, env, spool, clock, reap)
    assert queue.select() == folders[1]
    queue.launch(folders[1], None, Job)
    assert queue.select() == folders[1] and queue.task is None
    (folders[1] / "cancel").touch()
    queue.launch(folders[1], True, Job)
    assert queue.select() == folders[0] and queue.task is None

    async def work():
        queue.launch(folders[0], True, Job)
        now[0] += 10
        assert queue.select() is None
        assert not queue.maintenance(reap, settings)
        await queue.task
        assert queue.maintenance(reap, settings)
        assert not queue.maintenance(reap, settings)
        assert queue.task is None

    asyncio.run(work())
    assert jobs == folders[:1]
    assert maintenance == [(tmp_path, True), (tmp_path, False)]
    assert queue.changed("tool")
    queue.update("tool", "1.0")
    assert not queue.changed("tool")
    queue.heartbeat()
    assert spool.read(tmp_path / "worker.json") == {**env, "seen": 500.0}
    assert "seen" not in env


def test_streamed_7z_rejects_nonzero_exit_after_valid_tar(tmp_path, monkeypatch):
    raw = BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        entry = tarfile.TarInfo("sample.txt")
        entry.size = 3
        archive.addfile(entry, BytesIO(b"abc"))
    stream = BytesIO(raw.getvalue() + b"x" * 80000)
    proc = SimpleNamespace(stdout=stream, wait=lambda: 1)
    monkeypatch.setattr(media_unpack.subprocess, "Popen", lambda *a, **kw: nullcontext(proc))
    with pytest.raises(ValueError):
        media_unpack.unpack(tmp_path / "sample.7Z", tmp_path, max_files=2, budget=3, reserve=0)
    assert stream.read() == b""


def test_metadata_reader_kills_producer_before_wait_on_overflow(tmp_path, monkeypatch):
    events = []

    def read(limit):
        assert limit == (16 << 20) + 1
        return range(limit)

    proc = SimpleNamespace(stdout=SimpleNamespace(read=read), kill=lambda: events.append("kill"))
    monkeypatch.setattr(media_metadata.subprocess, "Popen", lambda *a, **kw: nullcontext(proc))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "source.url").write_bytes(b"")
    target = tmp_path / "metadata.json"
    with pytest.raises(ValueError):
        media_metadata.run("downloader", "proxy", target)
    assert events == ["kill"] and not target.exists()


def test_async_translation_context_loss_reaches_the_same_job(monkeypatch):
    conn = SimpleNamespace(cleaner=False, routed=True)
    job = translate.Job("t", 3, conn, "model")
    calls = []

    async def context(*args):
        calls.append(args)
        return "session"

    async def chunk(*args, **kwargs):
        assert kwargs["remote"] == "session"
        raise translate_text.ContextLost("gone")

    monkeypatch.setattr(translate.cleaner_route, "context", context)
    monkeypatch.setattr(translate.cleaner_route, "forget", lambda *args: calls.append(args))
    monkeypatch.setattr(translate_text, "chunk", chunk)
    with pytest.raises(translate_text.ContextLost):
        asyncio.run(translate._chunk(job, "sample", "en", "ru"))
    assert calls == [(conn, "translate", "t")] * 2
    assert job.request is None


def test_recording_cancellation_aborts_before_next_part(monkeypatch):
    cuts = []
    job = SimpleNamespace(listen_media_id="copy", dubbing=None, minutes_kind=None)
    monkeypatch.setattr(transcripts, "_store", lambda *_: None)

    async def cut(source, start, length, path):
        cuts.append((source, start, length, path))

    async def cancelled(path):
        raise asyncio.CancelledError

    monkeypatch.setattr(transcripts.audio, "cut", cut)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute(core.recording_transcribe(job, "source", 61, 60, "tmp", "whole", cancelled)))
    assert cuts == [("source", 0.0, 30.5, "tmp")]


def test_translation_cancel_stops_only_its_source_scan(monkeypatch):
    touched = []

    async def cancel(uid, scan):
        touched.append((uid, scan))

    monkeypatch.setattr(translate.ocr, "request_cancel", cancel)
    job = translate.Job("t", 7, None, "model", cancel=True)
    with pytest.raises(translate._Cancelled):
        asyncio.run(translate._await_scan(job, {"scan_id": "scan"}))
    assert touched == [(7, "scan")]


def test_dubbing_rechecks_connection_after_busy_retry(monkeypatch):
    import clock
    import video_dub

    checks = []
    calls = []

    def connection(job, section):
        checks.append((job.user_id, section))
        if len(checks) > 1:
            raise PermissionError
        return "engine", "model"

    async def busy(*args, **kwargs):
        calls.append(args[:2])
        raise translate_text.Busy()

    async def pause(seconds):
        assert seconds == 5

    monkeypatch.setattr(clock, "NOW", lambda: 10.)
    monkeypatch.setattr(clock, "SLEEP", pause)
    monkeypatch.setattr(video_dub, "connection", connection)
    monkeypatch.setattr(translate, "preferences", lambda uid: ((), ""))
    monkeypatch.setattr(translate_text, "chunk", busy)
    job = SimpleNamespace(user_id=7, language="en")
    task = core.dubbing_translate(job, [(0, 5000, "One")], lambda _: None)
    with pytest.raises(PermissionError):
        asyncio.run(execute(task))
    assert checks == [(7, "translate")] * 2
    assert calls == [("engine", "model")]
