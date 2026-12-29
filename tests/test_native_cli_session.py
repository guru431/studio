"""Поля Studio CLI, Android, лимит пробы и границы ответов Messages."""
from types import SimpleNamespace
import base64

import httpx
import pytest

from studio_native import core


def test_settings_and_endpoint_without_path_or_userinfo(golden):
    for url in ("", "http://example.test", "https://example.test:8020", "https://example.test/path",
                "https://user@example.test", "https://example.test?", "https://example.test#", "https://тест.invalid"):
        golden(core.cli_valid_endpoint, url, httpx.URL(url))
    for retry in (True, False):
        golden(core.cli_settings, '{"model":"abc"}', True, True, retry, None)


def test_bind_profile_separates_desktop_environment_and_android(golden):
    data = dict(model="m", effort="low", context=4000, output=1200, compact=2900, aliases={}, timeout_ms=1000,
                disable_traffic=True, disable_telemetry=True, disable_cost_warnings=False)
    for android in (True, False):
        params = (data, {"model": "ANTHROPIC_MODEL"}, ("high", "low"), android, "main")
        profile = {"effort": "high"}
        core.cli_bind_profile(profile, *params)
        golden.check("cli_bind_profile", profile)
        assert ("android_profile" in profile) == android
        with pytest.raises(ValueError, match="model"):
            core.cli_bind_profile({"model": "other"}, *params)
        for owner in (True, False):
            for purpose in (None, "agent", "vision", "unknown"):
                for vision in (None, "main", "image"):
                    golden(core.cli_target_model, "m", android, owner, purpose, vision)


def test_check_interval_and_revocation(golden):
    args = dict(hello={"studio": True}, studio_checking=False, last_studio_probe=10,
                studio_warning="old", studio_verified=None)
    right = SimpleNamespace(**args)
    for now, info, probe in [(39, {"allowed": True}, True), (40, {"allowed": True}, True), (41, None, False)]:
        actual = golden(core.cli_check_plan, right, info, probe, now)
        golden.check("planned", right)
        answer = {"model": "test"} if actual[0] else actual[1]
        golden.check("cli_check_reply", core.cli_check_reply(right, "x", answer, actual[0]))
        golden.check("replied", right)
    assert right.studio_verified is None and right.studio_warning is None
    for content in ("auth", [], [{"text": "Blue."}]):
        for changed in (False, True):
            golden(core.cli_probe_result, content, "vision", changed, "model", 4096)


def test_response_status_and_lazy_chunks(golden):
    for status in (200, 202, 302, 401, 599, 600):
        golden(core.cli_response_status, status, "text/event-stream; charset=utf-8")
    for size in (0, 1, 65535, 65536, 65537, 131072):
        block = b"\xff"*size
        chunks = core.CliChunks(block)
        assert iter(chunks) is chunks
        parts = list(chunks)
        assert not list(chunks)
        golden.check("CliChunks", parts)
        assert b"".join(base64.b64decode(s) for s in parts) == block
