"""Совместимость выдачи страницы и снимка диалога с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def message(mid, **extra):
    return dict(id=mid, via="server", status="done", role="assistant", content="answer", unchosen=0, tools=None,
                reasoning=None, reasoning_sec=None, cleaner_raw=None, cleaner_request=None, model="m", created=1,
                todo=None, usage=None, gen_ms=None, total_ms=None, applied_parameters=None, skill=None, error=None) | extra


def test_message_batch_groups_variants_and_overlays_running_answer():
    task = Record(steps=[], content="live", thought_out=lambda: ("thinking", 2), scan_state=None, waited=lambda: 1,
                  card_wait=(1, 0), recovery="continue", reported_tokens=10)
    rows = [message("u", role="user"), message("a", unchosen=1), message("b", status="streaming")]
    active = {"b": task}
    view = {"file": {"name": "a"}}
    shown = same("dialog_message_batch", rows, {"u": [{"id": "file"}]}, view, {"b": {"id": 5}}, None, active,
                 (lambda: 1, 10, "failed", lambda *args: {"busy": True}))
    assert shown[0]["attachments"] == [view["file"]]
    assert len(shown[1]["variants"]) == 2 and shown[1]["content"] == "live"
    assert shown[1]["pending"] == {"id": 5}
    same("dialog_prior_queries", "chat", {"created": 2, "rowid": 3})
    same("dialog_variant_choice", "c", "a", {"created": 2, "rowid": 3})


def test_snapshot_excludes_missing_files_and_omits_private_reasoning():
    rows = [message("q", role="user")]
    files = {"q": [dict(media_id=mid, kind="image", name="n") for mid in ("gone", "kept")]}
    def show(row, attachments):
        return dict(row, tools=[], reasoning="secret")
    snapshot, saved = same("dialog_snapshot", None, rows, files, False, show, lambda mid: mid == "kept")
    assert snapshot["messages"][0]["reasoning"] is None
    assert saved == ["kept"]


def test_idle_expiry_and_web_controls():
    browser = message("a", via="browser", status="streaming", alive_at=5)
    assert not same("chat_browser_alive", browser, lambda: 10, 5)
    assert same("chat_answer_busy", [browser, message("s", status="streaming")], lambda: 10, 6) == "server"
    for api in (core, reference):
        for protected in (False, True):
            out = {"proxied": True, "cleaner": False, "web": True}
            controls = {"mcp_ok": False}
            api.dialog_web_controls(out, controls, {"protected": protected}, None, lambda *a, **k: ["search"])
            result = api.dialog_controls(out, {"id": 1, "web_consent": 0}, controls, {"mcp_ids": []}, {}, None,
                                         lambda *args: True)
            assert result["external_web"] is (not protected)
            assert result["mcp_ok"] is True


def test_encoding_and_cancellation():
    for length in (0, 1, 2, 3, 65537):
        same("chat_photo_url", b"x" * length, "image/png")
    for shutdown in (True, False):
        for stopped in (True, False):
            status, error = same("turn_cancelled", shutdown, stopped, "reason")
            same("turn_dispatch_result", status, error, 2, {})
