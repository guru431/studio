from types import SimpleNamespace

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


LIMITS = SimpleNamespace(ANSWER_MAX=8, STRAY_MAX=2, REASONING_MAX=4, SUMMARY_TOKENS=1,
                         NO_ANSWER="нет", CUT_SIZE="…", SUMMARY_NOTE="обзор")
PARTS = SimpleNamespace(LOOPED="петля", THINK_LONG="долго")


def run(api, lines, silent=False, part=False, thinking=False):
    events = []
    task = SimpleNamespace(content="", applied_parameters={}, thinking=thinking)

    def delta(piece):
        task.content += piece
        events.append(("text", piece))

    task._delta = delta
    task._think_end = lambda: events.append(("end", None))
    task._think = lambda thought: events.append(("thought", thought))
    task._report_tokens = lambda usage: events.append(("usage", dict(usage)))
    stream, calls, counts = api.ChatRound(silent, part, LIMITS, PARTS, "сбой"), api.ToolCalls(), {}
    for i, line in enumerate(lines):
        done, error = stream.feed(line, task, calls, counts, lambda: i + .5)
        if done or error:
            break
    return (done, error, stream.started, stream.ending, stream.text, task.content, task.applied_parameters,
            calls.finish(), events, counts)


def test_stream_sse_and_callbacks():
    lines = ["", "data:xx", "data:[]", "other", 'data:{"applied_parameters":{"top_p":0.1}}',
             'data:{"choices":[{"delta":{"reasoning":"🙂а","content":"я"}}]}',
             'data:{"choices":[{"delta":{"content":"\\ud800"}}]}',
             'data:{"choices":[{"delta":{"tool_calls":[{"id":"a","function":{"name":"f","arguments":"{"}}]}}]}',
             'data:{"choices":[{"delta":{"tool_calls":[{"function":{"arguments":"}"}}]},"finish_reason":"tool_calls"}]}',
             'data:{"usage":{"completion_tokens":12}}', "data:[DONE]"]
    for silent, part in ((False, False), (False, True), (True, False)):
        expected = run(reference, lines, silent, part)
        assert run(core, lines, silent, part) == expected
        assert expected[2:5] == (5.5, "tool_calls", "я�")
        assert expected[7] == [("a", "f", "{}")]
    for tail in ('data:{"error":{"message":"LiteLLM.APIConnectionError: down"}}', 'data:{"error":{}}',
                 'data:{"error":true}', 'data:{"error":"bad"}', 'data:{"choices":[{"delta":{"tool_calls":[{"index":64}]}}]}',
                 'data:{"choices":[{"delta":{"content":"字12345678"}}]}', 'data:{"choices":[{"delta":{"reasoning":"abcde"}}]}',
                 "data:[DONE]"):
        for flags in ((), (True,), (False, True), (False, True, True)):
            assert run(core, [tail], *flags) == run(reference, [tail], *flags)


def test_mcp_reply_caps_and_duplicate_keys():
    for silent, part in ((True, False), (False, False), (False, True)):
        for text in ("", "я", "🙂" * 7, "0" * 10):
            same("mcp_delta", text, 2, silent, part, LIMITS)
            same("mcp_thought", {"reasoning": text}, silent, part, 4)
    call = SimpleNamespace(name="f", arguments="invalid")
    for args in (None, {}, {"n": 123, "a": [1, "Я"]}):
        same("stream_call_key", call, {}, args)
        same("stream_call_key", call, {"f": (SimpleNamespace(sid=5), "fn", "", {})}, args)
    same("held_tools", {"f": "x", "g": "y"}, ["y"], {"z", "a"})
    same("stream_sse", "done", {"text": "🙂\n\""})


def test_summary_payload_and_unmodified_original():
    for layout in ((None, None, 0), (3, None, 1), (3, 1, 0), (1, 2, 4), (0, 0, 0)):
        same("summary_layout_fits", layout, 8)
    for openai in (False, True):
        for thinking in (False, True):
            same("summary_request", "старое", "новое", "итог", "модель", openai, thinking, LIMITS)
    messages = [{"role": "system"}, {}, {"role": "user", "content": [{"type": "text", "text": "й"}]}, {}]
    changed = same("compacted_dialog", messages, 2, "а")
    assert changed[1]["content"][0]["text"] == "ай"
    assert messages[2]["content"][0]["text"] == "й"
