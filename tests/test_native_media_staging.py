"""Границы локального воркера и медиатеки."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import media_sandbox
from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_sandbox_permissions_and_resource_limit_are_specific_to_the_command():
    work, data, code = Path("job"), Path("data"), Path("code")
    rights = (media_sandbox.READ_FILE, media_sandbox.READ, media_sandbox.WRITE, media_sandbox.WORK_FILES)
    rules = same("media_sandbox_rules", work, data, True, None, "lib", rights)
    assert not {work, data, work / "job.json"}.intersection(rules)
    assert rules[data / "inputs"] == media_sandbox.READ
    assert rules[data / "output"] == media_sandbox.WORK_FILES
    for office in (True, False):
        rules = same("media_sandbox_rules", work, None, office, code, "lib", rights)
        assert rules[code] == rules[Path("lib")] == media_sandbox.READ
        assert bool(rules[work] & (1 << 9)) is office
        assert Path("/opt/studio/video-tools") not in rules
    for operation in ([], ["--document"], ["--audio", "ffmpeg"], ["--document", "office"], ["tool"]):
        result = same("media_sandbox_command", ["runner", "work", *operation], 900, 10)
        if result is not None:
            assert result[-1] == (900 if operation[0] == "tool" else 10)


def test_job_status_access_proxy_selection_and_required_source():
    assert same("media_ready", {"ready": True, "seen": 9}, 29)
    assert not same("media_ready", {"ready": True, "seen": 9}, 30)
    for owner in (2, 3):
        assert same("media_owned", {"owner": owner}, {"owner": 2}, 2) is (owner == 2)
    folders = [Path(name) for name in ("own", "running", "purged", "other")]

    def read(path, _):
        return {"owner": 7 if path.parent.name == "other" else 5}

    assert same("media_job_list", folders, 5, read, lambda p: p.name == "purged",
                lambda p, _job: p.name) == ["own", "running"]
    assert same("media_active", folders, lambda p: {"state": p.name}, {"running"}) == [(Path("running"), "running")]
    assert same("media_start_error", {"kind": "edit"}, lambda: False, None)[0] == 422
    assert same("media_start_error", {"kind": "download", "download": {"cookies": True}}, None, lambda: True) is None
    for mode in ("configured", "direct", "personal", "custom"):
        job = {"owner": 5, "download": {"proxy": mode}, "proxy_sealed": "fixture"}
        same("media_download_proxy", job, {}, lambda: "server", lambda uid: str(uid).encode(),
             bytes.decode, lambda target: SimpleNamespace(url=target))
    for backend in (core, reference):
        with pytest.raises(ValueError, match="proxy settings"):
            backend.media_download_proxy(job, {}, None, None, lambda _: "", None)


def test_library_change_zip_and_legacy_results_keep_path_scope():
    def exercise(backend):
        entries = {}

        def create(index, path, size, created):
            return backend.library_create(index, str(len(index)), path, size, created)

        folder = backend.library_edit(entries, "mkdir", [], "", "Видео", lambda: 1, create)
        first = create(entries, "video.mp4", 100, 2)
        backend.library_edit(entries, "move", [first], folder, "", lambda: 3, create)
        assert backend.library_prefix(entries, folder) == "Видео/"
        files = backend.library_zip(entries, [folder], Path("lib"), 7, lambda root, uid, key: root / str(uid) / key)
        assert files == [("Видео/", None, 1), ("Видео/video.mp4", Path("lib/7/1"), 2)]
        return entries, files

    assert exercise(core) == exercise(reference)
    for indexed in (False, True):
        same("media_result_paths", [("video.mp4", "a")], {"owner": 3, "created": 4}, Path("data/job"),
             lambda p, n: p / n, lambda root, uid, ident: root / str(uid) / ident, indexed)
        same("media_result_headers", "видео.mp4", indexed)
