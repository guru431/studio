"""Сверка событий, отложенной записи фрагментов и результата MCP."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")

_LIMITS = SimpleNamespace(ANSWER_MAX=12, REASONING_MAX=4, MODEL_ABORTED="стоп", CUT_SIZE="…", REASONING_CUT="…",
                          THINK_EVERY_SEC=2, STRAY_MAX=10)


class _Task(SimpleNamespace):
    @property
    def content(self):
        return self.answer.text


def _events(api):
    events = []

    def put(kind, data):
        events.append((kind, data))

    task = _Task(usage={}, reported_tokens=None, put=put, thinking=True, think_from=None,
                 reasoning=api.TurnText(), answer=api.TurnText(), reasoning_cut=False, conn=None,
                 message_id="m", steps=[], _encoded_steps=[], part=None, saved=0, fresh=False,
                 thought_out=lambda: (None, None), _save=lambda: events.append(("save", None)))
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE messages(id, status, content, reasoning, reasoning_sec, tools)")
        db.execute("INSERT INTO messages(id,status) VALUES ('m','streaming')")
        for n in (1, 1, 2):
            api.stream_report(task, {"in": 5, "out": n})
        for piece in ("раз", "два", "три"):
            yield api.stream_think(task, piece, 2, _LIMITS, None)
        assert task.reasoning_cut and task.reasoning.text == "разд…"
        for n, piece in enumerate(("а", "б", "в", "г")):
            api.stream_delta(db, task, piece, lambda: n, 2)
        assert task.answer.text == "абвг" and task.fresh
        assert db.execute("SELECT content FROM messages").fetchone()[0] == "абв"
        yield api.stream_step(db, task, {"kind": "note", "note": "тест"})
        yield db.execute("SELECT * FROM messages").fetchone()
        yield events


def test_stream_usage_emission_thought_limit_and_checkpoint():
    assert list(_events(core)) == list(_events(reference))


def _response(api, part, ending):
    events = []
    task = SimpleNamespace(answer=api.TurnText(), usage={}, gen_sec=None, applied_parameters={}, recovery=None,
                           _report_tokens=events.append, _think=events.append, _think_end=lambda: events.append("end"),
                           _delta=events.append)
    usage = {"prompt_tokens": 2, "completion_tokens": 3}
    reply = {"reasoning": "шаг", "tool_calls": [{"id": "a", "function": {"name": "f", "arguments": "{}"}}]}
    handlers = lambda: 5, lambda *args: args, "долго"
    response = "ответ", ending, usage, reply
    result = api.stream_mcp_result(task, response, (False, part, 1), api.ToolCalls(), _LIMITS, handlers)
    return result, task.usage, task.gen_sec, events


def test_mcp_reasoning_tool_calls_abort_and_legacy_completion():
    for part in (False, True):
        for ending in ("abort", None, "tool_calls"):
            assert _response(core, part, ending) == _response(reference, part, ending)
