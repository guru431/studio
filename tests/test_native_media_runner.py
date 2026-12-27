"""Планы и вывод медиаворкера без запуска внешних программ."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_worker_tools_commands_services_and_download_reuse():
    for versions in ({"ffmpeg": "v", "yt-dlp": ""}, {"ffmpeg": "a", "yt-dlp": "b"}):
        for intel in (True, False):
            same("worker_tools", True, versions, True, intel)
    for operation in ("doctor-download", "edit", "doctor-edit", "download"):
        for edit in (None, {}, {"asr": True}, {"remote": True}):
            same("worker_needs", {"kind": operation, "edit": edit})
    for subs, verified in ((True, None), (False, "verified")):
        same("worker_download_commands", ["https://example.test/1", "https://example.test/2"], "run", "config",
             "binary", subs, verified)
    services = same("worker_job_services", {"asr": 2, "remote": 1}, "http://example.test", "fixture")
    same("worker_secrets", services | {"empty_key": ""})
    job = {"owner": 4, "download": {"quality": "480", "proxy": "direct"}}
    for owner in (4, 5):
        for quality in ("480", "720"):
            same("worker_reuse", {"owner": owner, "download": {"quality": quality, "reuse": True}}, job)


def test_worker_state_log_limits_and_command_redaction():
    paths = ("/control", "/data")
    for raw in (b" ", b" /control/ffmpeg -i /data/input \xff "):
        same("worker_command", raw, paths)

    def simulate(api):
        job = Record(status={"route": "configured"}, secrets=["private"], youtube_login=True,
                     log_bytes=0, download_error="bad")
        env = api.worker_begin(job, {"TEST": "A"}, {"TEST": "B"}, {1: "file"}, 1)
        assert not job.youtube_login and not job.download_error and "route" not in job.status
        results = []
        for line in ("Команда: /control/run /data/private", "HTTP Error 429", "Unable to extract",
                     "No space left on device", "ERROR: [youtube] Sign in to confirm you're not a bot"):
            results.append(api.worker_event(job, line, paths, False))
        assert job.status["command"] == "run ***"
        output = {"reason": "empty"}
        api.media_job_log(output, "download", results[-1][1])
        assert output["reason"] == "youtube_login"
        return vars(job), env, results, output

    assert simulate(core) == simulate(reference)


def test_media_limits_jobs_and_proxy_selection():
    same("media_job_page", [{"created": 4}, {"created": 5}, {"created": 4, "another": True}])
    for sources in ([], ["in"]):
        for audio in (True, False):
            same("media_job_inputs", Record(edit=True, sources=sources, library_audio=audio), 500)
        for entries in ({}, {"in": {"size": None}}, {"in": {"size": 0}}):
            same("media_source_status", entries, sources, 22)
    same("media_source_status", {}, ["missing"], 0)
    for reserve, inputs, free in ((102, 0, 100), (100, 25, 224), (100, 25, 225)):
        same("media_job_space", 100, reserve, inputs, free)
    for key in ("next", None):
        same("media_resume_info", {"download": {"cookies": True}}, False, key)

    def choose(api, mode, local, configured):
        options = {"proxy": mode, "proxy_url": "fixture" if mode == "custom" else ""}
        if mode == "configured" and configured is None:
            with pytest.raises(ValueError):
                api.media_proxy_mode(options, 2, lambda uid: local, lambda: configured)
            return options
        url = api.media_proxy_mode(options, 2, lambda uid: local, lambda: configured)
        assert "proxy_url" not in options
        return options, url

    for mode in ("default", "custom", "direct", "configured"):
        for personal, configured in ((b"test", True), (None, True), (None, None)):
            assert choose(core, mode, personal, configured) == choose(reference, mode, personal, configured)
