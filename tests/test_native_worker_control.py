"""Проверка решений воркера между чтением метаданных и изменением файлов."""
import errno
from pathlib import Path
from types import SimpleNamespace

import pytest

import media_options
from studio_native import core


def test_worker_limits_check_mux_copy_archive_entries_then_free_space():
    def exercise(backend):
        tracker = SimpleNamespace(track=None, begin=lambda _: None)
        job = SimpleNamespace(status={}, tracker=tracker, available=8)
        limits = 3, 10, 4
        assert backend.worker_budget(job, (3, 16), (0, 10), limits, None, lambda: 4) == ""
        assert backend.worker_budget(job, (4, 17), (0, 0), limits, None, None) == "size"
        assert backend.worker_budget(job, (3, 17), (0, 0), limits, None, None) == "quota"
        backend.worker_track(tracker, {"operation": "probe"}, lambda: "input")
        assert tracker.track is None
        backend.worker_track(tracker, {"operation": "unpack"}, lambda: "input")
        assert backend.worker_budget(job, (4, 16), (0, 0), limits, lambda: (3, 100), lambda: 3) == "space"
        assert job.status["disk_free"] == 3
        backend.worker_failure(job.status, OSError(errno.ENOSPC, "full"), {errno.ENOSPC}, 7.)
        assert job.status["reason"] == "space"
        return job.status

    assert exercise(core) == {'disk_free': 3, 'state': 'failed', 'finished': 7.0, 'reason': 'space'}


def test_worker_skips_staged_disappeared_or_cancelled_jobs():
    def exercise(backend):
        folders = list(map(Path, ("open", "removed", "expired", "recent", "next", "cancelled")))
        states = {p: "uploading" if i < 4 else "queued" for i, p in enumerate(folders)}
        removed = []

        def age(path):
            if path.parent.name == "removed":
                raise FileNotFoundError()
            return 10 if path.parent.name == "recent" else 11

        def status(folder):
            assert folder.name != "open"
            return {"state": states[folder]}

        backend.media_idle_uploads(folders, {folders[0]}, status, age, 10, lambda folder, _: removed.append(folder))
        assert removed == [Path("expired")]
        return backend.worker_waiting(folders[1:], status, lambda p: p.name == "cancelled")

    assert exercise(core) == [Path("next")]


def test_media_job_stages_private_proxy_separately_and_resumes_with_existing_assets(golden):
    def exercise(backend):
        def options(proxy, url=""):
            return media_options.Download(urls=["https://example.test/a"], proxy=proxy, proxy_url=url).model_dump()

        with pytest.raises(ValueError) as error:
            backend.media_stage_job({"download": options("configured")}, 3, 1., True, {}, None, lambda: None)
        assert error.value.args[:2] == (409, "media_proxy")
        url = "https://proxy.example.test"
        job = {"download": options("custom", url)}
        assert backend.media_stage_job(job, 3, 2., True, {}, None, None) == url
        assert "proxy_url" not in job["download"] and job["owner"] == 3
        job.update(proxy_sealed="sealed", completed=[[0, "old", "gone"]])
        options_, refusal = backend.media_retry_plan(job, SimpleNamespace(cookies=True, direct=True), {}, None)
        assert refusal is None and options_["proxy"] == "direct"
        resumed, phase = backend.media_retry_manifest(job, 3, "id", options_, [[1, "current", "ok"]], {"ok": {}}, 4.)
        assert "proxy_sealed" not in resumed and phase == "uploading"
        assert resumed["completed"] == [[1, "current", "ok"]]
        return job, resumed

    golden.check("exercise", exercise(core))
