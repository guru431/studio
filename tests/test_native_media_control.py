"""Границы конфигурации, запуска и повторной загрузки в медиатеке."""
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from studio_native import core


def test_resume_does_not_inherit_unrelated_settings(golden):
    data = {"download": {"proxy": "custom", "saved_cookies": True}, "proxy_sealed": "example", "other": 1}
    options = golden(core.resume_options, data, True, True, track=True)
    assert options == {"proxy": "direct", "cookies": True}
    job = golden(core.resume_job, data, 3, "original", options, [], 500.0, track=True)
    assert "proxy_sealed" not in job and "other" not in job
    options = golden(core.resume_options, data, False, False, track=True)
    assert golden(core.resume_job, data, 3, "original", options, [], 500.0, track=True)["proxy_sealed"] == "example"
    assert "cookies" not in data["download"]


def test_media_services_and_limits(golden):
    worker = {"ready": True, "seen": 1, "versions": {"yt-dlp": "1.1"}}
    settings = {"asr": "", "asr_key": "", "remote": "https://example.org", "remote_key": "example"}
    for now in (21, 21.01):
        info = golden(core.media_capabilities, worker, settings, False, None, 100, now, track=True)
        assert info["ready"] is (now == 21) and info["remote"] and "remote_key" not in info
    golden(core.media_capabilities, {}, settings, True, "http://example.org", 100, 21, track=True)
    for download, edit in ((SimpleNamespace(translate=True), None),
                           (None, SimpleNamespace(asr=True, remote=True)),
                           (None, SimpleNamespace(asr=False, remote=True))):
        golden(core.media_unavailable, SimpleNamespace(download=download, edit=edit), worker, settings, track=True)
    for settings in (["2", "", "", ""], ["٣", "+1", "3", "123456789"], ["0", "1", "", ""]):
        golden(core.media_limits, {"urls": ["a", "b", "c"]}, False, settings, track=True)
    golden(core.media_release, '<h2 id="versions">FFmpeg 6.1.1</h2>', True, track=True)
    golden(core.media_release, "v2026.01.01", False, track=True)
    with pytest.raises(ValueError, match="version"):
        core.media_release("FFmpeg 1.0", True)


def test_library_previews_and_result_exclusions(golden):
    files = {"first": {"path": "каталог/ФАЙЛ.MP3", "size": 0}, "second": {"path": "другое", "size": None}}
    items = golden(core.media_sources, files, track=True)["items"]
    golden(core.media_previews, items, {".mp3": "audio/mpeg"}, track=True)
    assert items[0]["preview"] == "audio/mpeg" and "preview" not in items[1]
    paths = [PurePosixPath(name) for name in ("b", "a/.tmp/sub", "a/я", "c.part", "d.part-frag", ".hidden")]
    assert golden(core.output_files, [(p, p.parts) for p in paths], track=True) == [paths[2], paths[0]]


def test_scripts_match_posix_quoting_and_do_not_mix_environment(golden):
    flags = ["--format", "mp4+aac", "a'b", 'x"y', "*.mkv", "", "--option=val", "ролик", "$1", "@%+=:,./-"]
    golden(core.download_script, "/usr/bin/yt-dlp", flags, ["--foo", "two words"], track=True)
    golden(core.converter_script, "/usr/bin/ffmpeg", "/tmp/one's copy/след", track=True)
    golden(core.worker_environment, {"PATH": "/bin"}, "/home", "/home/deno", "", "", track=True)
    golden(core.worker_environment, {}, "/home", "/cache", "http://127.0.0.1:8080", "/data", track=True)
    assert golden(core.worker_services, {"other": 12, "asr": "http://example.org", "asr_pin": ""}, track=True) == {
        "ASR_URL": "http://example.org"}


def test_file_limits_and_download_failures(golden):
    golden(core.track_inputs, "mux_subs", 2, ".SRT", track=True)
    golden(core.track_inputs, "join", 50, ".bin", track=True)
    with pytest.raises(ValueError, match="input count"):
        core.track_inputs("mux_subs", 1, "")
    with pytest.raises(ValueError, match="subtitle"):
        core.track_inputs("burn_subs", 2, ".txt")
    for size, scratch in ((12, 4), (13, 4), (13, 5)):
        golden(core.worker_limit, 8, size, 1, scratch, 9, 4, 6, track=True)
    for login, error in ((True, "blocked"), (False, "blocked"), (False, "")):
        golden(core.download_failure, login, error, {"retry": 1}, track=True)
