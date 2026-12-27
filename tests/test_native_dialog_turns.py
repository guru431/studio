from datetime import date
from types import SimpleNamespace

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_turn_and_browser_parameters():
    from chat_core import AnswerIn

    for keep in (False, True):
        raw = '{"temperature":0.2,"reasoning_effort":"low"}'
        sampling, params = same("turn_parameters", {"temperature": 0.1}, raw, {"reasoning_effort": None}, keep)
        assert ("reasoning_effort" in params) == keep
        same("browser_turn", ("u", "a"), "url", "m", [], params, sampling, False)
    body = AnswerIn(status="error", content="ответ", error=" причина ", usage={"in": 12}, total_ms=300)
    assert same("browser_answer_fields", body)["usage"] == {"in": 12}
    for status in ("error", "streaming", "done"):
        row = dict(role="assistant", via="browser", status=status, content="ответ")
        same("browser_answer", row, body)


def test_dialog_patches_and_views():
    from chat_core import ChatPatch

    for fields in ({}, dict(title=" \t ", pinned=False, thinking=True, web=False),
                   dict(title=" имя ", sampling={"temperature": 0.8}, role_id=None, effort=None)):
        body = ChatPatch(**fields)
        same("dialog_patch_fields", body)
        same("dialog_profile_fields", body)
    row = dict(connection_id=5, model="m", mcp_model_sid=None, protected_used=0, web=1, summary=None)
    other = dict(row, protected_used=1)
    assert same("dialog_model_changed", row, other, True)
    assert not same("dialog_model_changed", row, other, False)
    for conn in (None, SimpleNamespace(proxied=True, routed=False, cleaner=False)):
        same("dialog_source_flags", {"connection_id": 5}, row, conn, False, False, True)
    assert same("dialog_page_view", {}, row, {}, [], 0, [])["summary"] is None
    for role in ("assistant", "user"):
        same("turn_history_policy", {"m": [dict(message_role=role, cleaner_used=1)]}, False)
    same("dialog_title", None, SimpleNamespace(regenerate=False, text="   "), '{"name":"X","chars":1}', 16)


def test_pending_state_and_browser_options():
    view = {"allow_text": False, "options": ["ок"]}
    for raw in (None, " нет ", " ок "):
        same("pending_answer", view, raw)
    same("pending_signature", "c", SimpleNamespace(action="answer", answer="да"))
    payload = {"messages": [], "steps": [1]}
    for millis in (None, 0, 1309):
        message = dict(content="ok", reasoning=None, reasoning_sec=None, usage='{"in":2}', gen_ms=millis, total_ms=9)
        same("pending_resume_fields", message, payload, "ask", "answer", "да")


def test_labels_and_limits():
    for zone in ("Europe/Moscow", "Asia/Tbilisi"):
        same("chat_prompt_date", date(2026, 12, 27), zone, ["w"] * 7, ["m"] * 12)
    for row in (None, ("-99",), ("n",), (None,), ("9" * 100,), (" 3 ",)):
        same("chat_tool_rounds", row, 7, 1, 25)
    same("chat_history_excerpt", "abc🙂д", 4, "…")
    same("chat_summary_head", "hello", "skill", "({})")
