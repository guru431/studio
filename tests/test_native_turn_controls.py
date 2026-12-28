"""Совместимость повторов и контекста хода с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_compaction_selection_forced_retry_and_changed_history():
    import chat_limits as limits
    messages = [dict(role=role, content="x" * 8000) for role in ["system", "user", "assistant", "user"]]

    def run(api, force, compacted, mcp):
        for limit in (None, 4000, 100000):
            for ids in ([], [["m1"], ["m2"], ["m3"]]):
                task = Record(limit=limit, history_end=3, compacted=compacted, mcp_model_sid=mcp, mcp_model_tool=None,
                              _request=lambda offer: messages, params={}, ratio=3.)
                plan = api.TurnCompaction(task, [], force, limits, lambda _: 2)
                yield plan.needed, plan.error
                choice = plan.select(task, ids, limits, lambda i: None)
                yield choice, plan.error, task.compacted
                if choice:
                    yield plan.failure("reason", limit, None, "fallback")

    for force in (False, True):
        for compacted in (False, True):
            for mcp in (None, 2):
                inputs = force, compacted, mcp
                assert list(run(core, *inputs)) == list(run(reference, *inputs))


def test_tool_calls_overflow_and_confirmation_identity():
    import chat_limits as limits
    import web

    remote = Record(name="x", arguments="{}", id="id")
    task = Record(mcp=Record(calls={"x": (None, "tool", "srv", {})}, specs=[1]), tools=["search"],
                  mcp_rules="", messages=[dict(role="system", content="base")], _web_on=lambda: True)
    for offer in (True, False):
        same("turn_request_messages", task, offer, web.specs, limits, "MCP")
    for n in (0, limits.CALLS_PER_ROUND):
        for confirmed in (remote, Record(**vars(remote)), None):
            task.confirmed = confirmed
            args = task, remote, n, {}, lambda *args: True, web.args_of, limits
            _, _, prompt = same("turn_mcp_action", *args)
            assert (prompt is not None) == (n == 0 and confirmed is not remote)
        same("turn_builtin_action", "ask_user", "ask", n, limits)
        for kind in ("unknown", "search"):
            same("turn_web_action", task, remote, kind, n, web, limits)
    for api in (core, reference):
        task.messages = []
        api.turn_tool_response(task, remote, {"text": "reply"}, lambda s: s["text"])
        assert task.messages == [{"role": "tool", "tool_call_id": "id", "content": "reply"}]
    for limit in (None, 2, 4000):
        task.limit, task.ratio = limit, 3.5
        task._compact_tool_results = lambda budget, offer: 12
        same("turn_fit_result", task, {"text": "я" * 9000}, limits)
    same("turn_retain_queries", "c", 1)


def test_scans_checkpoint_and_chat_stream_timing():
    same("turn_scan_query", ["a", "b"])

    def run(api):
        events = []
        task = Record(scan_state=None, fresh=False, user_id=1, put=lambda *e: events.append(e),
                      saved=0, content="t", message_id="m", thought_out=lambda: (None, None))
        deadline = 0
        for now, state in ((1, "queued"), (2, "done")):
            deadline, ready = api.turn_scan_progress(task, (1, 2), [{"state": state}], deadline,
                                                     lambda _: True, lambda: now, 12)
            yield deadline, ready, list(events)
            yield api.turn_checkpoint(task, now, 2)
        feed = api.ChatFeed(0, 2)
        for kind, data, now in (("delta", "🙂", 1), ("ping", None, 1), ("delta", "文", 2),
                                ("think", None, 3), ("done", {}, 4)):
            yield feed.accept(kind, data, now, "d", lambda _: False)

    assert list(run(core)) == list(run(reference))


def test_cleaner_replacement_clipping_and_final_error():
    import chat_limits as limits

    def run(api):
        class Task:
            mcp_model_sid = None
            answer = api.TurnText()

            @property
            def content(self):
                return self.answer.text

            @content.setter
            def content(self, value):
                self.answer = api.TurnText(value)

            def put(self, *args):
                events.append(args)

            def _save(self):
                events.append(self.content)

        task, events = Task(), []
        for data in ({"text": "🙂", "raw": "x", "status": "done"}, {"raw": "abcde"},
                     {"text": "abcde", "error": "fail"}):
            result = api.turn_cleaner_piece(task, "done", data, Record(ANSWER_MAX=3, CUT_SIZE="…"))
            yield result, task.content, list(events)
        for ending in ("stop", "length", None):
            yield api.turn_completion(task, ending, [], "abc", False, limits), task.content

    assert list(run(core)) == list(run(reference))
