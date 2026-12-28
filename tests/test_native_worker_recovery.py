"""Восстановление очереди после перезапуска медиаворкера."""
import os
from types import SimpleNamespace

import pytest

import media_spool as spool
import media_worker
from studio_native import core, reference


def test_restart_drops_unfinished_output_and_credentials_only(tmp_path, monkeypatch):
    monkeypatch.setattr(media_worker, "time", SimpleNamespace(time=lambda: 500.))
    monkeypatch.setenv("STUDIO_MEDIA_DATA", str(tmp_path / "mount"))
    job = tmp_path / ("a" * 32)
    job.mkdir()
    spool.prepare(job)
    work = spool.work(job)
    spool.write(job / "status.json", {"state": "running"})
    (job / "cookies.txt").touch()
    (job / "run").mkdir()
    (work / "output").mkdir()
    (work / "output" / "incomplete").touch()
    (work / "partial").mkdir()
    (work / "partial" / "video.part").touch()
    media_worker.reap(tmp_path, startup=True)
    assert spool.status(job) == {"state": "failed", "reason": "restart"}
    assert not (job / "cookies.txt").exists() and not (job / "run").exists()
    assert not (work / "output").exists() and not (work / "inputs").exists()
    assert (work / "partial" / "video.part").is_file()


@pytest.mark.parametrize("engine", [reference, core])
def test_legacy_recovery_before_expiry_and_failed_publish_keeps_files(tmp_path, engine):
    jobs = []
    events = []
    for rank in [3, 1, 2]:
        path = tmp_path / str(rank)
        (path / "output").mkdir(parents=True)
        spool.write(path / "job.json", {"owner": 42})
        spool.write(path / "status.json", {"state": "done", "published": rank})
        os.utime(path / "status.json", (100, 100))
        jobs.append(path)

    def publish(path, job, status, snapshots):
        rank = status["published"]
        events.append((job["owner"], rank, len(snapshots)))
        snapshots[rank] = True
        return rank != 2

    engine.worker_recover(iter(jobs), True, 101 + spool.TTL, spool, publish, None, None)
    assert events == [(42, 1, 0), (42, 2, 1), (42, 3, 2)]
    assert [p.exists() for p in jobs] == [False, False, True]


@pytest.mark.parametrize("engine", [reference, core])
def test_library_rejects_escape_and_keeps_old_indices(tmp_path, engine):
    output = tmp_path / "output"
    output.mkdir()
    (tmp_path / "outside").write_bytes(b"other")
    (output / "track").write_bytes(b"valid")
    names = ["../outside", "missing", "track"]
    with pytest.raises(FileNotFoundError):
        engine.library_stage(names, output, tmp_path, False, None)
    result = engine.library_stage(names, output, tmp_path, True, lambda src, dst: dst.write_bytes(src.read_bytes()))
    assert list(result) == [2]
    assert result[2][0] == tmp_path / "2"
    assert engine.library_measure(result) == {2: (5, (output / "track").stat().st_mtime)}
