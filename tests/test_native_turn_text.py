"""Буфер хода, приём ответа MCP и проекции каталога."""
from types import SimpleNamespace

import httpx
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected, name
    return actual


def test_turn_text_unicode_tail_cap_and_separators():
    def run(api):
        buf = api.TurnText("ответ🙂")
        for i, piece in enumerate(["", "и", "\x1f", "字", "e\u0308", "\r\n"]):
            buf.append(piece)
            yield len(buf), buf.text, buf.needs_space()
            yield buf.clip(9, "…"), buf.text
            buf.replace_tail(i, piece)
            yield len(buf), buf.text
        buf.replace_tail(len(buf) + 1, "x")
        yield buf.text

    assert list(run(core)) == list(run(reference))


def test_stream_limit_includes_answer_from_before_a_pause():
    limits = SimpleNamespace(ANSWER_MAX=6, CUT_SIZE="…")

    def run(api):
        class Task:
            answer = api.TurnText("до🙂")
            applied_parameters = {}

            @property
            def content(self):
                return self.answer.text

            @content.setter
            def content(self, value):
                self.answer = api.TurnText(value)

            def _think_end(self):
                pass

            def _delta(self, piece):
                self.answer.append(piece)

        task = Task()
        calls = api.ToolCalls()
        stream = api.ChatRound(False, False, limits, None, "сбой")
        for text in ("字", " б", "ещё"):
            line = 'data:{"choices":[{"delta":{"content":"' + text + '"}}]}'
            done, error = stream.feed(line, task, calls, {}, lambda: 1.5)
            yield done, error, task.content, stream.text

    expected = list(run(reference))
    assert list(run(core)) == expected
    assert expected[-1][1] and expected[-1][2] == "до🙂字 б…"


def test_thought_resume_pause_and_limits():
    limits = SimpleNamespace(STRAY_MAX=5, THINK_EVERY_SEC=2, REASONING_MAX=9, REASONING_CUT="…")

    def run(api, enabled, local):
        task = SimpleNamespace(stray=0, thought=-float("inf"), think_from=None, reasoning=api.TurnText("a"),
                               reasoning_cut=False, thinking=enabled, conn=1, model=1, reasoning_sec=1.5)
        for i, piece in enumerate(("🙂", " b", "字", "очень", "долго")):
            yield api.thought_fragment(task, piece, i, limits, lambda *_: local)
            yield api.turn_thought(task, lambda: i + .5)
            if i == 1:
                api.turn_thought_end(task, lambda: 1.75)
        api.turn_thought_end(task, lambda: 4.5)
        yield api.turn_thought(task, None), task.reasoning_cut, task.stray

    for enabled in (False, None, True):
        for local in (True, False):
            assert list(run(core, enabled, local)) == list(run(reference, enabled, local))


def test_card_wait_output_and_scan_limits():
    for previous in (None, (1., 2.), (1., 3.)):
        for holding in (False, True):
            same("turn_card_wait", previous, 4., holding, 2.)
    for params in ({}, {"max_tokens": 40}, {"max_tokens": 2, "max_completion_tokens": 2**80}):
        for limit in (None, 42, 44):
            same("turn_output_full", params, limit, 2)
    for rows in ([], [{"state": "done"}], [{"state": "error", "detail": None}, {"state": "cancelled"}]):
        same("turn_scan_failure", rows, 1, "Нельзя")


def test_mcp_reply_stream_limits_and_split_utf8():
    def result(api, kind, data, size, maximum):
        reply = api.McpReply(kind, maximum, 100, 2)
        for i in range(0, len(data), size):
            row = reply.feed(data[i:i+size])
            if row is not None:
                return row
        return reply.finish()

    for mime, data in [
            ("application/json", b'\xef\xbb\xbf{"id":2,"result":"\\ud800"}'),
            ("application/json", b'{"id":"2","result":true}'),
            ("text/event-stream; charset=utf-8", 'data: {"id":1}\r\n\r\ndata: {"id":2,\ndata: "result":"甲🙂"}\n\n'.encode()),
            ("text/event-stream", b'data: {"id":2}')]:
        for size in (1, 2, 5, len(data)):
            expected = result(reference, mime, data, size, len(data))
            assert result(core, mime, data, size, len(data)) == expected
            for api in (reference, core):
                with pytest.raises(OverflowError):
                    result(api, mime, data, size, len(data) - 1)


def test_mcp_session_headers_identity_and_catalog():
    from mcp_client import FORBIDDEN
    row = SimpleNamespace(session="x", version="1", instructions="  текст🙂\n ", prompts=[], trimmed=True)
    values = {"token": "token", "headers": {"authorization": "a", "AcCePt": "x", "x-Studio-User": "other",
                                             "X-Id": "a", "x-id": "b"}}
    for user in (None, "owner"):
        for rpc in (False, True):
            headers = same("mcp_headers", values, FORBIDDEN, user, row, rpc, httpx.Headers)
            assert headers.get("x-studio-user") == user
            assert ("mcp-session-id" in headers) == rpc
    for shared in (False, True):
        source = same("mcp_source_card", dict(id=1, name="x", user_id=None if shared else 2, dialog_default=1), True)
        for message in (None, "сбой"):
            same("mcp_empty_card", source, message)
        for hint in (None, {"open_world": True, "confirm": {}}):
            same("mcp_full_card", source, row, [], {}, 123, hint, 4)
        tools = [None, {"name": []}, {}, {"name": "models_list"}, {"name": "models_list"}]
        assert same("mcp_tool_names", tools) == {"models_list"}
        visible = same("mcp_chat_source_card", source, tools, ["model"], {}, False, False, [])
        hidden = same("mcp_chat_source_card", source, tools, [], None, True, True, [])
        same("mcp_section_catalog", [visible, hidden, {"unavailable": True}], 10)


def test_mcp_discovery_and_retries():
    def run(api):
        state = SimpleNamespace(calls={}, specs=[], web_search_name=None, open_world=set(), notes=[], instructions=[])
        catalog = SimpleNamespace(trimmed=True, instructions="текст")
        offers = [("a", {"name": "one"}, {}, False, True), ("b", {"name": "two"}, {}, True, True)]
        api.mcp_record_offers(state, "server", 1, catalog, offers, True, (3, 5, "до {}"))
        api.mcp_record_offers(state, "other", 2, catalog, [], False, (3, 5, "до {}"))
        saved = {"files": [], "retry_artifacts": [{"mime": "video/mp4", "name": "a"}, {"name": "b"}]}
        api.mcp_retry_update(saved, saved["retry_artifacts"][0], "1")
        partial = api.mcp_retry_finish(saved)
        api.mcp_retry_update(saved, saved["retry_artifacts"][0], None)
        return state, partial, api.mcp_retry_finish(saved), saved

    assert run(core) == run(reference)
    for section in ("video", "translate", "transcribe", "photo"):
        for cursor in (None, (12, 4)):
            sql, params = same("mcp_history_query", 7, section, cursor, section == "video", {"b", "a"}, "1", 10)
            assert sql.count("?") == len(params)
