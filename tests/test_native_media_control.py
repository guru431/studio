"""Границы конфигурации, запуска и повторной загрузки в медиатеке."""
from copy import deepcopy
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected and original == args
    return result


def test_resume_does_not_inherit_unrelated_settings():
    data = {"download": {"proxy": "custom", "saved_cookies": True}, "proxy_sealed": "example", "other": 1}
    options = same("resume_options", data, True, True)
    assert options == {"proxy": "direct", "cookies": True}
    job = same("resume_job", data, 3, "original", options, [], 500.0)
    assert "proxy_sealed" not in job and "other" not in job
    options = same("resume_options", data, False, False)
    assert same("resume_job", data, 3, "original", options, [], 500.0)["proxy_sealed"] == "example"
    assert "cookies" not in data["download"]


def test_media_services_and_limits():
    worker = {"ready": True, "seen": 1, "versions": {"yt-dlp": "1.1"}}
    settings = {"asr": "", "asr_key": "", "remote": "https://example.org", "remote_key": "example"}
    for now in (21, 21.01):
        info = same("media_capabilities", worker, settings, False, None, 100, now)
        assert info["ready"] is (now == 21) and info["remote"] and "remote_key" not in info
    same("media_capabilities", {}, settings, True, "http://example.org", 100, 21)
    for download, edit in ((SimpleNamespace(translate=True), None),
                           (None, SimpleNamespace(asr=True, remote=True)),
                           (None, SimpleNamespace(asr=False, remote=True))):
        same("media_unavailable", SimpleNamespace(download=download, edit=edit), worker, settings)
    for settings in (["2", "", "", ""], ["٣", "+1", "3", "123456789"], ["0", "1", "", ""]):
        same("media_limits", {"urls": ["a", "b", "c"]}, False, settings)
    same("media_release", '<h2 id="versions">FFmpeg 6.1.1</h2>', True)
    same("media_release", "v2026.01.01", False)
    for module in (reference, core):
        with pytest.raises(ValueError, match="version"):
            module.media_release("FFmpeg 1.0", True)


def test_library_previews_and_result_exclusions():
    files = {"first": {"path": "каталог/ФАЙЛ.MP3", "size": 0}, "second": {"path": "другое", "size": None}}
    items = same("media_sources", files)["items"]
    same("media_previews", items, {".mp3": "audio/mpeg"})
    assert items[0]["preview"] == "audio/mpeg" and "preview" not in items[1]
    paths = [PurePosixPath(name) for name in ("b", "a/.tmp/sub", "a/я", "c.part", "d.part-frag", ".hidden")]
    assert same("output_files", [(p, p.parts) for p in paths]) == [paths[2], paths[0]]


def test_scripts_match_posix_quoting_and_do_not_mix_environment():
    flags = ["--format", "mp4+aac", "a'b", 'x"y', "*.mkv", "", "--option=val", "ролик", "$1", "@%+=:,./-"]
    same("download_script", "/usr/bin/yt-dlp", flags, ["--foo", "two words"])
    same("converter_script", "/usr/bin/ffmpeg", "/tmp/one's copy/след")
    same("worker_environment", {"PATH": "/bin"}, "/home", "/home/deno", "", "")
    same("worker_environment", {}, "/home", "/cache", "http://127.0.0.1:8080", "/data")
    assert same("worker_services", {"other": 12, "asr": "http://example.org", "asr_pin": ""}) == {
        "ASR_URL": "http://example.org"}


def test_file_limits_and_download_failures():
    same("track_inputs", "mux_subs", 2, ".SRT")
    same("track_inputs", "join", 50, ".bin")
    for module in (reference, core):
        with pytest.raises(ValueError, match="input count"):
            module.track_inputs("mux_subs", 1, "")
        with pytest.raises(ValueError, match="subtitle"):
            module.track_inputs("burn_subs", 2, ".txt")
    for size, scratch in ((12, 4), (13, 4), (13, 5)):
        same("worker_limit", 8, size, 1, scratch, 9, 4, 6)
    for login, error in ((True, "blocked"), (False, "blocked"), (False, "")):
        same("download_failure", login, error, {"retry": 1})
