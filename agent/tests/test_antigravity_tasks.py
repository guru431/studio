"""Подзадачи Antigravity читаются из снимков SQLite, включая незавершённый workflow."""

import sqlite3
from pathlib import Path

import pytest

from studio_agent import antigravity, antigravity_tasks
from studio_agent.errors import Refused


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


async def test_live_and_saved_workflow_children_and_history(cli, tmp_path):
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
    history = await runner.subagent_history(project, CHAT, FINISHED)
    assert [item["text"] for item in history["items"]] == ["Check the document", "Checked", "Check complete"]
    assert history["complete"]
    with pytest.raises(Refused, match="not_found"):
        await runner.subagents(tmp_path / "another", CHAT)
    with pytest.raises(Refused, match="not_found"):
        await runner.subagent_history(project, CHAT, UNRELATED)


def test_invalid_session_id_does_not_read_child(cli):
    assert not antigravity_tasks.listing(cli, "../bad")["items"]
    assert antigravity_tasks.history(cli, "../bad") == {"items": [], "complete": False}
