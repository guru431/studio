"""Поля Studio CLI, Android, лимит пробы и границы ответов Messages."""
from types import SimpleNamespace
import base64

import httpx
import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(name, *args):
    try:
        expected = getattr(reference, name)(*args)
    except PermissionError:
        with pytest.raises(PermissionError):
            getattr(core, name)(*args)
    else:
        assert getattr(core, name)(*args) == expected
        return expected


def test_settings_and_endpoint_without_path_or_userinfo():
    for url in ("", "http://example.test", "https://example.test:8020", "https://example.test/path",
                "https://user@example.test", "https://example.test?", "https://example.test#", "https://тест.invalid"):
        _same("cli_valid_endpoint", url, httpx.URL(url))
    for retry in (True, False):
        _same("cli_settings", '{"model":"abc"}', True, True, retry, None)


def test_bind_profile_separates_desktop_environment_and_android():
    data = dict(model="m", effort="low", context=4000, output=1200, compact=2900, aliases={}, timeout_ms=1000,
                disable_traffic=True, disable_telemetry=True, disable_cost_warnings=False)
    for android in (True, False):
        params = (data, {"model": "ANTHROPIC_MODEL"}, ("high", "low"), android, "main")
        left, right = {"effort": "high"}, {"effort": "high"}
        reference.cli_bind_profile(left, *params)
        core.cli_bind_profile(right, *params)
        assert left == right and ("android_profile" in right) == android
        with pytest.raises(ValueError, match="model"):
            core.cli_bind_profile({"model": "other"}, *params)
        for owner in (True, False):
            for purpose in (None, "agent", "vision", "unknown"):
                for vision in (None, "main", "image"):
                    _same("cli_target_model", "m", android, owner, purpose, vision)


def test_check_interval_and_revocation():
    args = dict(hello={"studio": True}, studio_checking=False, last_studio_probe=10,
                studio_warning="old", studio_verified=None)
    left, right = SimpleNamespace(**args), SimpleNamespace(**args)
    for now, info, probe in [(39, {"allowed": True}, True), (40, {"allowed": True}, True), (41, None, False)]:
        expected = reference.cli_check_plan(left, info, probe, now)
        actual = core.cli_check_plan(right, info, probe, now)
        assert expected == actual and left == right
        answer = {"model": "test"} if actual[0] else actual[1]
        assert reference.cli_check_reply(left, "x", answer, expected[0]) == core.cli_check_reply(right, "x", answer, actual[0])
        assert left == right
    assert right.studio_verified is None and right.studio_warning is None
    for content in ("auth", [], [{"text": "Blue."}]):
        for changed in (False, True):
            _same("cli_probe_result", content, "vision", changed, "model", 4096)


def test_response_status_and_lazy_chunks():
    for status in (200, 202, 302, 401, 599, 600):
        _same("cli_response_status", status, "text/event-stream; charset=utf-8")
    for size in (0, 1, 65535, 65536, 65537, 131072):
        block = b"\xff"*size
        chunks = core.CliChunks(block)
        assert iter(chunks) is chunks
        parts = list(chunks)
        assert not list(chunks)
        assert parts == list(reference.CliChunks(block))
        assert b"".join(base64.b64decode(s) for s in parts) == block
