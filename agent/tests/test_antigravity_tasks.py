"""Подзадачи Antigravity читаются из снимков SQLite, включая незавершённый workflow."""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from platform_fs import create_directory_link
from studio_agent import antigravity, antigravity_tasks, projects
from studio_agent.errors import Refused
from studio_agent.turns import _Turn


PARENT, WORKER, FINISHED, OTHER, UNRELATED = [f"00000000-0000-0000-0000-{n:012}" for n in range(1, 6)]
CHAT = "10000000-0000-0000-0000-000000000001"


def varint(number):
    out = bytearray()
    while number >= 128:
        out.append((number & 127) | 128)
        number >>= 7
    return bytes(out) + bytes([number])


def field(number, data):
    if isinstance(data, str):
        data = data.encode()
    return varint(number * 8 + 2) + varint(len(data)) + data


def integer(number, value):
    return varint(number * 8) + varint(value)


def timestamp(seconds, nanos=0):
    return integer(1, seconds) + integer(2, nanos)


@pytest.fixture
def cli(tmp_path, monkeypatch):
    folder = tmp_path / ".gemini" / "antigravity-cli"
    (folder / "conversations").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with sqlite3.connect(folder / "conversation_summaries.db") as db:
        db.execute("CREATE TABLE conversation_summaries(conversation_id TEXT PRIMARY KEY, title TEXT, status TEXT, "
                   "not_fully_idle INTEGER, killed INTEGER, parent_conversation_id TEXT, last_modified_time INTEGER)")
        db.executemany("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?)", [
            (WORKER, "", "CASCADE_RUN_STATUS_BUSY", 1, 0, "", 3),
            (FINISHED, "", "CASCADE_RUN_STATUS_IDLE", 0, 0, "", 2),
            (UNRELATED, "", "CASCADE_RUN_STATUS_BUSY", 1, 0, "", 1),
        ])
    for session, caller in [(WORKER, PARENT), (UNRELATED, OTHER)]:
        with sqlite3.connect(folder / "conversations" / (session + ".db")) as db:
            db.execute("CREATE TABLE trajectory_metadata_blob(data BLOB)")
            edge = field(1, caller) + field(3, field(2, "run_workflow")) + field(4, "Live")
            db.execute("INSERT INTO trajectory_metadata_blob VALUES (?)", (field(6, caller) + field(12, field(1, edge)),))
    with sqlite3.connect(folder / "conversations" / (PARENT + ".db")) as db:
        db.execute("CREATE TABLE steps(idx INTEGER, step_type INTEGER, step_format INTEGER, metadata BLOB, step_payload BLOB)")
        name = field(4, field(2, "run_workflow"))
        row = field(4, field(1, FINISHED) + field(2, "Finished"))
        update = field(140, field(2, field(3, field(10, row))))
        db.execute("INSERT INTO steps VALUES (23,132,0,?,?)", (name, field(5, name) + update))
    with sqlite3.connect(folder / "conversations" / (FINISHED + ".db")) as db:
        db.execute("CREATE TABLE steps(idx INTEGER, step_type INTEGER, status INTEGER, step_format INTEGER, "
                   "metadata BLOB, step_payload BLOB)")
        finish = field(4, field(2, "finish") + field(3, '{"result":"Check complete"}'))
        db.executemany("INSERT INTO steps VALUES (?,?,3,0,?,?)", [
            (1, 14, b"", field(19, field(2, "Check the document"))),
            (2, 15, b"", field(20, field(3, "Checked") + field(7, "Internal data"))),
            (3, 132, finish, field(5, finish)),
        ])
    return folder


async def test_live_and_saved_workflow_children_and_history(cli, tmp_path, monkeypatch):
    project = tmp_path / "project"
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    runner.aliases.put(project, CHAT, PARENT)
    first = await runner.subagents(project, CHAT)
    assert first == {"items": [{"id": WORKER, "title": "Live", "status": "running"},
                               {"id": FINISHED, "title": "Finished", "status": "completed"}], "complete": True}
    with sqlite3.connect(cli / "conversation_summaries.db") as db:
        db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE', not_fully_idle=0 "
                   "WHERE conversation_id=?", (WORKER,))
    assert (await runner.subagents(project, CHAT))["items"][0]["status"] == "completed"
    monkeypatch.setattr(antigravity_tasks, "_metrics", lambda *_: pytest.fail("История повторно считает расход"))
    history = await runner.subagent_history(project, CHAT, FINISHED)
    assert [item["text"] for item in history["items"]] == ["Check the document", "Checked", "Check complete"]
    assert history["complete"]
    with pytest.raises(Refused, match="not_found"):
        await runner.subagents(tmp_path / "another", CHAT)
    with pytest.raises(Refused, match="not_found"):
        await runner.subagent_history(project, CHAT, UNRELATED)


def test_workflow_metrics_while_running_and_after_finish(cli):
    start = field(7, timestamp(100, 250_000_000))
    with sqlite3.connect(cli / "conversation_summaries.db") as db:
        db.execute("ALTER TABLE conversation_summaries ADD COLUMN raw_summary BLOB")
        db.execute("UPDATE conversation_summaries SET raw_summary=? WHERE conversation_id=?",
                   (start + field(3, timestamp(103)), WORKER))
    # В выход уже включены рассуждения, а чтение и запись кэша отделены от входа.
    first = integer(2, 70) + integer(3, 30) + integer(4, 10) + integer(5, 90)
    first += field(7, "one") + integer(9, 20) + integer(10, 10)
    with sqlite3.connect(cli / "conversations" / (WORKER + ".db")) as db:
        db.execute("CREATE TABLE steps(idx INTEGER, step_type INTEGER, metadata BLOB)")
        db.executemany("INSERT INTO steps VALUES (?,?,?)", [
            (0, 14, field(1, timestamp(101))),
            (1, 15, field(9, first)),
            (2, 15, field(9, first)),
        ])
    running = antigravity_tasks.listing(cli, PARENT)["items"][0]
    assert running == {"id": WORKER, "title": "Live", "status": "running", "started_at": 100.25,
                       "total_tokens": 200}
    with sqlite3.connect(cli / "conversations" / (WORKER + ".db")) as db:
        second = integer(2, 13) + integer(3, 7) + field(11, "two")
        db.execute("INSERT INTO steps VALUES (3,23,?)", (field(9, second),))
    with sqlite3.connect(cli / "conversation_summaries.db") as db:
        db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE', not_fully_idle=0, "
                   "raw_summary=? WHERE conversation_id=?", (start + field(3, timestamp(110, 125_000_000)), WORKER))
    assert antigravity_tasks.listing(cli, PARENT)["items"][0] == {
        **running, "status": "completed", "ended_at": 110.125, "duration_ms": 9875, "total_tokens": 220}


def test_step_times_without_summary_and_no_partial_token_total(cli, monkeypatch):
    with sqlite3.connect(cli / "conversations" / (FINISHED + ".db")) as db:
        db.execute("UPDATE steps SET metadata=? WHERE idx=1", (field(1, timestamp(200)),))
        db.execute("UPDATE steps SET metadata=? WHERE idx=2", (field(9, integer(2, 42) + integer(3, 8)),))
        db.execute("UPDATE steps SET metadata=? WHERE idx=3", (field(8, timestamp(205)),))
    row = antigravity_tasks.listing(cli, PARENT)["items"][1]
    assert row == {"id": FINISHED, "title": "Finished", "status": "completed", "started_at": 200,
                   "ended_at": 205, "duration_ms": 5000, "total_tokens": 50}
    monkeypatch.setattr(antigravity_tasks, "MAX_METRIC_STEPS", 2)
    limited = antigravity_tasks.listing(cli, PARENT)["items"][1]
    assert limited["status"] == "completed" and "total_tokens" not in limited


def test_bad_step_metadata_does_not_hide_stopped_task_or_summary_times(cli):
    with sqlite3.connect(cli / "conversation_summaries.db") as db:
        db.execute("ALTER TABLE conversation_summaries ADD COLUMN raw_summary BLOB")
        db.execute("UPDATE conversation_summaries SET killed=1, raw_summary=? WHERE conversation_id=?",
                   (field(7, timestamp(100)) + field(3, timestamp(105)), FINISHED))
    with sqlite3.connect(cli / "conversations" / (FINISHED + ".db")) as db:
        db.execute("UPDATE steps SET metadata=? WHERE idx=2", (field(9, b"\x80"),))
    assert antigravity_tasks.listing(cli, PARENT)["items"][1] == {
        "id": FINISHED, "title": "Finished", "status": "stopped", "started_at": 100,
        "ended_at": 105, "duration_ms": 5000}


def test_oversized_protobuf_counters_never_wrap_or_expose_partial_totals(cli):
    with sqlite3.connect(cli / "conversations" / (FINISHED + ".db")) as db:
        db.execute("UPDATE steps SET metadata=? WHERE idx=1", (field(9, integer(2, 42)),))
        for value in (2**64 - 1, 2**64 + 1):
            db.execute("UPDATE steps SET metadata=? WHERE idx=2", (field(9, integer(3, value)),))
            db.commit()
            row = antigravity_tasks.listing(cli, PARENT)["items"][1]
            assert row["status"] == "completed" and "total_tokens" not in row


def test_linked_cli_root_keeps_tasks_but_links_inside_do_not_redirect_reads(cli, tmp_path):
    alias = tmp_path / "linked"
    create_directory_link(cli, alias)
    assert [row["id"] for row in antigravity_tasks.listing(alias, PARENT)["items"]] == [WORKER, FINISHED]
    assert antigravity_tasks.history(alias, FINISHED)["complete"]
    nested = tmp_path / "nested"
    nested.mkdir()
    create_directory_link(cli / "conversations", nested / "conversations")
    assert not antigravity_tasks.history(nested, FINISHED)["items"]
    with pytest.raises(FileNotFoundError), antigravity_tasks._read(cli, f"conversations/{FINISHED}.db"):
        pass


def test_invalid_session_id_does_not_read_child(cli):
    assert not antigravity_tasks.listing(cli, "../bad")["items"]
    assert antigravity_tasks.history(cli, "../bad") == {"items": [], "complete": False}


def test_unrelated_workflows_cannot_evict_older_children_or_disclose_their_history(cli):
    child = "00000000-0000-0000-0000-000000000099"
    with sqlite3.connect(cli / "conversation_summaries.db") as db:
        db.execute("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?)",
                   (child, "Earlier", "CASCADE_RUN_STATUS_IDLE", 0, 0, PARENT, 0))
        db.executemany("INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?)",
                       [(f"90000000-0000-0000-0000-{i:012}", "", "CASCADE_RUN_STATUS_BUSY", 1, 0, "", 10 + i)
                        for i in range(110)])
    result = antigravity_tasks.listing(cli, PARENT, metrics=False)
    assert {row["id"] for row in result["items"]} == {WORKER, FINISHED, child}
    assert result["complete"]


async def test_live_prompt_usage_excludes_previous_steps_and_reconciles_acp_once(cli, tmp_path, monkeypatch):
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    runner.choices.update(CHAT, context={"usage": {"total": 90, "output": 20}, "used": 70, "limit": 500})
    turn = _Turn(tmp_path, projects.pid(tmp_path.name), CHAT, "t")
    runner._turns[CHAT] = turn
    ready = asyncio.Event()
    events = []
    def emit(frame):
        events.append(frame["e"])
        if frame["e"].get("turn_tokens") == 150:
            ready.set()
    runner.emit = emit
    db_path = cli / "conversations" / (PARENT + ".db")
    def add(idx, input_count, output, cached, key):
        record = integer(2, input_count) + integer(3, output) + integer(5, cached) + field(11, key)
        with sqlite3.connect(db_path) as db:
            db.execute("INSERT INTO steps VALUES (?,15,0,?,?)", (idx, field(9, record), b""))
    add(24, 70, 20, 0, "previous")
    class Rpc:
        info = {"agentInfo": {"version": antigravity.antigravity_cli.VERSION}}
        inbox = asyncio.Queue()
        async def request(self, method, params, **kwargs):
            if method == "session/new":
                return {"sessionId": PARENT}
            add(25, 30, 20, 100, "current")
            add(26, 30, 20, 100, "current")
            await asyncio.wait_for(ready.wait(), 1)
            assert turn.context["usage"]["total"] == 240
            return {"stopReason": "end_turn", "usage": {"totalTokens": 202, "inputTokens": 60,
                    "outputTokens": 42, "cachedReadTokens": 100}}
        async def disconnect(self):
            pass
    async def connect(*args, **kwargs):
        return Rpc()
    monkeypatch.setattr(antigravity, "USAGE_POLL", 0)
    runner._connect = connect
    await runner._run(turn, "Запрос", None, None, [])
    assert ready.is_set()
    assert events[-1]["status"] == "done"
    assert events[-1]["turn_tokens"] == 202
    assert events[-1]["turn_output_tokens"] == 42
    assert runner.choices.details(CHAT)["context"]["usage"]["total"] == 292
