"""The quota contract uses the native CLI's subscription windows."""

import json
from types import SimpleNamespace

import pytest

from studio_agent import antigravity_usage, subscription


PAYLOAD = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
    {"name": "Gemini Models", "buckets": [
        {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.6234,
         "reset_time": "2026-12-17T12:00:00Z"},
        {"id": "gemini-5h", "window": "5h", "remaining_fraction": 0}]},
    {"name": "Claude and GPT models", "buckets": [
        {"id": "3p-weekly", "window": "weekly", "remaining_fraction": 1},
        {"id": "missing", "window": "5h", "remaining_fraction": None}]},
]}}}


def test_quota_labels_preserve_unpaired_surrogates_for_ascii_frames():
    group = {"name": "Group \ud800", "buckets": [
        {"id": "sample", "window": "custom", "name": "\udcff", "remaining_fraction": 0.125}]}
    payload = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [group]}}}
    window, = antigravity_usage.parse(payload, 123)["windows"]
    assert json.loads(json.dumps(window, ensure_ascii=True))["label"] == "Group \ud800 · \udcff"


async def test_antigravity_quota_reads_account_groups_once(monkeypatch, tmp_path):
    calls = []

    def execute(args, **kwargs):
        calls.append(args)
        assert kwargs["cwd"] == tmp_path and kwargs["timeout"] == 20
        assert kwargs["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"] == "true"
        return SimpleNamespace(returncode=0, stdout=json.dumps(PAYLOAD).encode(), stderr=b"")

    monkeypatch.setattr(antigravity_usage.subprocess, "run", execute)
    from studio_agent.antigravity import AntigravityRunner

    path = tmp_path / "agy.exe"
    runner = AntigravityRunner(lambda frame: None, home=tmp_path, find_cli=lambda: path)
    cache = subscription.UsageCache(now=lambda: 0, wall=lambda: 1000)
    first = await cache.read("antigravity", tmp_path, runner)
    both = await cache.read("antigravity", tmp_path, runner)
    assert first == both and calls == [[str(path), "usage", "--json"]]
    assert first["available"] and first["checked_at"] == 1000
    weekly, five_hours, other = first["windows"]
    assert (weekly["remaining_percent"], weekly["window_minutes"], weekly["resets_at"]) == (62.34, 10080, 1797508800)
    assert (five_hours["remaining_percent"], five_hours["window_minutes"]) == (0, 300)
    assert (other["remaining_percent"], other["resets_at"]) == (100, None)
    assert not first["statistics"]["available"]


@pytest.mark.parametrize(("payload", "returncode", "diagnostic"), [
    (b'{"status":"SUCCESS","command":{"name":"usage","data":{"groups":[]}}}', 0, b""),
    (b"bad output with private path", 0, b""),
    (b"", 1, b"Gemini API key account"),
])
def test_antigravity_reports_unavailable_quota_without_raw_cli_output(monkeypatch, tmp_path, payload, returncode, diagnostic):
    monkeypatch.setattr(antigravity_usage.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(returncode=returncode, stdout=payload, stderr=diagnostic))
    data = antigravity_usage.read(tmp_path / "agy.exe", tmp_path, 0)
    assert not data["available"] and data["windows"] == []
    assert "private path" not in str(data) and "Gemini API key account" not in str(data)
