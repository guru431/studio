"""Серверные контракты на границе Rust, SQLite и текущей задачи asyncio."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

import chat_context
import chat_native_tools as actions
import chat_tables
import chat_tools
from studio_native import core


def test_native_project_command_rechecks_before_store(monkeypatch, tmp_path):
    task = SimpleNamespace(user_id=8, chat_id="c", message_id="m")
    selected = {"notes.txt": "old"}
    src = tmp_path / "notes.txt"
    src.write_bytes(b"first ")
    monkeypatch.setattr(actions, "commands", lambda _: {"write_text_file"})
    monkeypatch.setattr(actions, "project", lambda _: "p")
    monkeypatch.setattr(actions, "selected", lambda *_: selected.copy())
    monkeypatch.setattr(actions.media, "path", lambda *_: src)

    async def publish(uid, chat, mid, files, *, finalize, limit):
        assert (uid, chat, mid) == (8, "c", "m")
        assert files == [("out.txt", "text/plain", "first вторая".encode())]
        assert finalize()
        selected["notes.txt"] = "new"
        assert not finalize()
        raise ValueError()

    monkeypatch.setattr(actions.files, "store_attachments", publish)
    args = {"filename": "out", "append_to": "notes.txt", "text": "вторая"}
    reply = asyncio.run(actions.call(task, "write_text_file", args))
    assert selected == {"notes.txt": "new"}
    assert "error" in reply and "documents" not in reply


def test_project_job_status_omits_private_fields():
    public = dict(id="1", section="photo", state="failed", started=1, finished=2)
    result, file = core.project_tool_result("job_status", None, [
        dict(public, title="private", filename="private", error="private", log="private")
    ])
    assert file is None and json.loads(result["text"]) == [public]


def test_usage_refusal_needs_two_complete_words_on_the_same_line():
    def refused(text):
        return chat_context._usage_refused(httpx.Response(400, text=text))

    assert refused("unknown" + "🙂" * 48 + "include_usage")
    assert refused("STREAM_OPTIONS: extra inputs are not permitted")
    assert not refused("unknown" + "🙂" * 49 + "include_usage")
    assert not refused("unknown кирSTREAM_OPTIONS")
    assert not refused("unsupported\nstream_options")
    assert not refused('unknown field {"stream_options":1}')
    assert not refused("unknown stream_options_extra")


def test_native_tool_catalog_preserves_limits_and_schema():
    assert {s["function"]["name"] for s in actions.SPECS} == actions.NAMES
    assert all(chat_tools.KIND_OF[name] == "document" for name in actions.NAMES)
    ask = chat_tools.ASK_USER["function"]["parameters"]
    assert ask["required"] == ["question"]
    assert ask["properties"]["options"]["items"]["maxLength"] == chat_tools.OPTION_MAX
    assert chat_tables.SPEC["function"]["parameters"]["additionalProperties"] is False
    todo = chat_tools.TODO_WRITE["function"]["parameters"]["properties"]["items"]
    assert todo["items"]["properties"]["status"]["enum"] == list(chat_tools.TODO_STATUSES)


def test_failed_watcher_start_still_cancels_started_tasks(env, schema_db, monkeypatch):
    import main
    import state

    env.db_path.write_bytes(schema_db)
    monkeypatch.setattr(state, "WATCHER", True)
    tasks = []

    def start():
        tasks.append(asyncio.create_task(asyncio.Event().wait()))
        return tasks[-1]

    def fail():
        raise RuntimeError("no sweeper")

    monkeypatch.setattr(main.videos, "start_watcher", start)
    monkeypatch.setattr(main.chat, "start_sweeper", fail)

    async def run():
        with pytest.raises(RuntimeError, match="no sweeper"):
            async with main.lifespan(main.app):
                pytest.fail("partial startup")
        assert len(tasks) == 1 and tasks[0].cancelled()

    asyncio.run(run())
