"""Проверка условий изменения чата, снимков и передачи MCP."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core


def test_profile_switch_and_validation_precedence(golden):
    targets = {"mcp_model_sid": 4, "model": "m"}
    levels = dict(mcp_ok=False, thinking_ok=False, effort_levels=["high"])
    conn = Record(proxied=True, cleaner=False, id=1)
    for model in (None, " ", "name"):
        body = Record(model_fields_set={"model", "effort"}, model=model, connection_id=None,
                      web=True, thinking=False, effort="low")
        golden(core.dialog_profile_target, body)
        for enabled in (False, True):
            checks = lambda c: enabled, lambda c, m: False, lambda c: False
            for source in (None, conn, Record(cleaner=True)):
                for protected in (False, True):
                    golden(core.dialog_profile_issue, body, {"protected_used": protected}, targets, source,
                         {"protected": 0}, levels, checks)
            body.web = False
        body.thinking = None
        assert core.dialog_profile_issue(body, {}, targets, None, None, levels, checks) == 'effort'
    for sid in (None, 4):
        golden(core.dialog_tool_support, [1], {"mcp_model_sid": sid}, targets, None)
        golden(core.dialog_pending_model, {"model": "m", "conn_id": 1}, "m", sid, conn)
    for edit in (None, {}):
        for keep in (False, True):
            golden(core.dialog_skill_valid, Record(skill_id="s", edit=edit, skill_keep=keep, regenerate=False))


def test_turn_metrics_do_not_count_silent_calls(golden):
    def run(api, silent):
        spent = []
        task = Record(usage={"in": 1}, gen_sec=None, applied_parameters={}, _report_tokens=spent.append)
        text = api.dialog_mcp_usage(task, "x\ud800", {"prompt_tokens": 2, "completion_tokens": True},
                                    {"applied_parameters": {"temperature": 0.1}}, silent, 1, lambda: 1.5)
        return task.usage, task.gen_sec, task.applied_parameters, spent, text

    for silent in (False, True):
        golden.check("run", run(core, silent))
    for continuing in (True, False, None):
        for text in ("", "word"):
            golden(core.dialog_end_round, None, [("id", "n", "{}")], text, continuing, lambda *x: x)
    assert core.dialog_tool_batch([("tool", "{}")], lambda *x: x) == [('', 'tool', '{}')]


def test_missing_mcp_finish_reason_does_not_authorize_tool_calls():
    task = Record(parts=0, rounds=0)
    calls = [("a", "lookup", "{}")]
    for continuing, text, expected in ((False, "", None), (False, "  ", None), (True, "", "stop"),
                                       (False, "text", "stop"), (None, "", "")):
        _, reason, tools, _ = core.dialog_end_round("", calls, text, continuing, lambda *args: args)
        assert reason == expected
        if expected is None:
            assert core.round_tools(task, True, tools, reason) is None and task.rounds == 0


def test_item_snapshot_uses_only_public_fields(golden):
    options = ({"done", "cancelled"}, {"messages": []})
    def media(uid, mid):
        return {"file": mid} if mid else None
    for kind in ("scans", "translations", "transcripts", "images", "videos", "speeches", "speech_chats"):
        row = dict(name="title", source_media_id="s", listen_media_id="l", duration=1, media_id="m", scan_id=None,
                   state="done", text="текст", voice_name="", voice="voice", size="large", seconds=3, prompt="p",
                   model="m", source_lang="ru", target_lang="en", detected_lang="", result_lang=None,
                   private=True)
        data = {"scans": [{"n": 1, "state": "done", "text": "page"}],
                "translations": ("source", "text"), "transcripts": []}.get(kind)
        for state in ("done", "cancelled", "queued"):
            row["state"] = state
            golden(core.dialog_shared_record, kind, [row] if kind == "speech_chats" else row, data, 1, True, media, options)


def test_mcp_chunk_receipts_and_tool_access(golden):
    assert core.mcp_upload_start(1, "audio/mpeg", "n") == {'size': 1, 'mime_type': 'audio/mpeg', 'storage': 'local', 'name': 'n'}
    assert core.mcp_upload_checksum(b"test") == b'{"sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"}'
    for result in (None, {"id": "a", "received": 4}, {"id": "a", "ready": True}, {"id": "a", "ready": 1}):
        for end in (None, 4):
            golden(core.mcp_upload_verified, result, "a", end)
    for protected in (False, True):
        for current in (False, True):
            for preview in (False, True):
                golden(core.mcp_file_delivery, current, protected, preview, "image/png", {"image/png"})
        golden(core.mcp_search_allowed, True, {"open_world": True, "confirm": None}, protected)
    assert core.mcp_search_allowed(True, {"open_world": True, "confirm": None}, False)
    assert not core.mcp_search_allowed(True, {"open_world": True, "confirm": {}}, False)
    assert not core.mcp_search_allowed(True, {"open_world": False}, False)
    with pytest.raises(KeyError):
        core.mcp_search_allowed(True, {"open_world": True}, False)
    items = [(i, {"open_world": i == "web"}, {}) for i in ("a", "b", "web")]
    assert core.mcp_section_gate(items, 2, 1, True, {}, lambda u, s, t: t != "b",
                lambda tool, rule: tool) == items[:1]
