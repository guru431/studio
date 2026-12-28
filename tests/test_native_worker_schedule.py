"""Поток журнала, повторы и публикация прерванного задания."""
from pathlib import Path
from types import SimpleNamespace

from studio_native import core, reference


def test_worker_stream_across_split_utf8_and_truncated_tail():
    def drain(lib):
        stream = lib.WorkerPipe()
        result = []
        for data in (b"xx\r\ny\rz", b"\nd\xd0", b"\xb0\n", b"a"*7000, b"b\nc", b""):
            result.extend(stream.push(data))
        return result, stream.finish(), stream.finish()

    assert drain(core) == drain(reference) == ([b"xx", b"y", b"z", "dа".encode(), b"a"*6000+b"b"], b"c", b"")


def test_quota_check_timeout_and_cancel():
    for lib in (core, reference):
        schedule = lib.WorkerSchedule(12., 3.)
        assert [schedule.poll(now, False) for now in (12., 12.5, 13., 15.)] == [
            ("", True), ("", False), ("", True), ("timeout", False)]
        assert schedule.poll(19., True) == ("cancelled", False)
        assert lib.worker_usage(iter([7, 0, 3])) == (3, 10)
        assert lib.worker_candidate(iter([("x", 3.), ("y", 1.), ("z", 1.)])) == "y"
        assert lib.worker_candidate([]) is None


def test_record_only_existing_and_matching_downloads():
    rows = [[0, "archive", "file"], [1, "ignored", "old"], [0, "gone", "missing"]]
    for lib in (core, reference):
        checked = []
        result = lib.worker_download_records(rows, {"file", "missing"}, lambda k: checked.append(k) or k == "file")
        assert result == {0: "archive\n"} and checked == ["file", "missing"]


def test_worker_controls_and_final_publication():
    def scenario(lib):
        env, extra = {}, {}
        job = SimpleNamespace(status={}, download_error="extractor", youtube_login=False,
                              tracker=SimpleNamespace(finished={"a": [1, "x"]}))
        assert lib.worker_retry(job, "refresh", env, extra, "old", "old", "c") == (False, "old")
        assert lib.worker_retry(job, "refresh", env, extra, "old", "new", "c") == (True, "new")
        lib.worker_retry(job, "cookies", env, extra, "new", None, "c")
        lib.worker_retry(job, "direct", env, extra, "new", None, "c")
        assert lib.worker_progress(job.status, False, 1, "", "download", 0, 3) == (True, True)
        assert lib.worker_progress(job.status, False, 1, "", "edit", 0, 3) == (True, False)
        partial = lib.worker_publication(job, {"kind": "download"}, [("a", "file"), ("b", "part")],
                                         True, "cancelled", {})
        empty = lib.worker_publication(job, {"kind": "download"}, [], True, "", {})
        return job.status, job.download_error, env, extra, partial, empty

    assert scenario(core) == scenario(reference)


def test_worker_commands_and_cleanup_paths():
    for restart in (False, True):
        for fn, args in (
            ("worker_cleanup_paths", (Path("control"), Path("storage"), restart)),
            ("worker_launcher", ("python", Path("tool"), [1, Path("input"), "output"])),
            ("worker_edit", (Path("runner"), restart, {"mode": "edit"})),
        ):
            assert getattr(core, fn)(*args) == getattr(reference, fn)(*args)
