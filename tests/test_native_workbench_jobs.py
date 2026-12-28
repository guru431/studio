"""Проверки доступа, размера и отмены задания до работы с файлами."""
from types import SimpleNamespace

import pytest

import media_spool as spool
from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


def test_access_requires_matching_manifest_and_private_metadata(tmp_path, engine):
    path = tmp_path / ("c" * 32)
    path.mkdir()
    job = {"owner": 4, "kind": "edit"}
    spool.write(path / "job.json", job)
    assert engine.media_verify_job(tmp_path, "../" + path.name, 4, spool, None) is None
    assert engine.media_verify_job(tmp_path, path.name, 5, spool, lambda _: job) is None
    assert engine.media_verify_job(tmp_path, path.name, 4, spool, lambda _: {"owner": 7}) is None
    assert engine.media_verify_job(tmp_path, path.name, 4, spool, lambda _: job) == (path, job)
    (path / "purge").touch()
    assert engine.media_verify_job(tmp_path, path.name, 4, spool, lambda _: job) is None


def test_replacement_budget_and_cancel_during_upload(tmp_path, engine):
    path = tmp_path / ("b" * 32)
    inputs = path / "inputs"
    inputs.mkdir(parents=True)
    (inputs / "old").write_bytes(b"old")
    (inputs / "other").write_bytes(b"12345")
    job = {"kind": "edit"}
    plan = engine.media_upload_plan(path, job, spool, 2, lambda: "old", None)
    assert plan == (inputs / "old", path / ".upload", spool.UPLOAD_MAX - 5, spool.DISK_FLOOR)

    def fail(*args):
        raise ValueError(*args)

    with pytest.raises(ValueError) as err:
        engine.media_upload_plan(path, job, spool, 2, lambda: "new", fail)
    assert err.value.args[:2] == (413, "media_files")
    spool.write(path / "status.json", {"state": "uploading"})
    stopped = []
    broker = SimpleNamespace(cancel=stopped.append)
    engine.media_stop_job(path, True, {path}, spool, broker)
    assert stopped == [path.name] and (path / "cancel").exists()
    assert spool.status(path) == {"state": "uploading"}
    engine.media_stop_job(path, True, set(), spool, None)
    assert spool.status(path) == {"state": "cancelled"}


def test_audio_bounds_preflight_and_growing_source(tmp_path, engine):
    source = tmp_path / "source"
    source.write_bytes(b"1234")
    with pytest.raises(ValueError):
        engine.audio_stage_files(tmp_path, [source], 1, 3, None, ValueError)
    calls = []

    def copy(src, dst, remaining):
        calls.append((src, dst, remaining))
        if remaining > 4:
            return remaining - 5

    with pytest.raises(ValueError):
        engine.audio_stage_files(tmp_path, [source, source], 2, 8, copy, ValueError)
    assert calls == [(source, tmp_path / "0", 8), (source, tmp_path / "1", 3)]
