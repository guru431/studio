"""Контракты CLI для Antigravity и Pi без сети и установленных программ."""

import asyncio
import os
from types import SimpleNamespace

import pytest

from studio_agent import acp, antigravity, pi_agent, projects
from studio_agent.errors import Refused
from studio_agent.turns import _Turn


@pytest.mark.skipif(os.name != "nt", reason="Antigravity returns /C:/ paths on Windows")
def test_antigravity_reads_windows_session_cwd(tmp_path):
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    assert runner._session_project({"cwd": "/" + tmp_path.as_posix()}, tmp_path)
    assert not runner._session_project({"cwd": "/" + (tmp_path / "other").as_posix()}, tmp_path)


async def test_antigravity_session_new_reports_missing_login(tmp_path):
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)

    class Unauthenticated:
        async def request(self, method, params):
            raise acp.RpcError.of(method, {"code": -32000, "message": "Authentication required"})

    with pytest.raises(Refused) as failure:
        await runner._new(Unauthenticated(), tmp_path)
    assert failure.value.code == "unsupported" and "Войдите в Google" in failure.value.message
    assert runner.catalog is None and runner.unavailable == "login"


@pytest.mark.parametrize("record,reported,allowed", [
    ({}, [], False), ({"additionalDirectories": ["other"]}, [], False),
    ({"additionalDirectories": []}, ["other"], False), ({"additionalDirectories": []}, [], True),
])
async def test_shared_antigravity_uses_only_confirmed_project_directories(tmp_path, record, reported, allowed):
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    async def row(project, target):
        return record
    runner._row = row

    class Rpc:
        studio_policy = SimpleNamespace(shared=True)
        async def request(self, method, params):
            assert method == "session/load" and params["additionalDirectories"] == []
            return {"sessionId": "session", "additionalDirectories": reported}

    if allowed:
        assert (await runner._open(Rpc(), tmp_path, "session"))["_studio_directories"] == []
    else:
        with pytest.raises(Refused) as failure:
            await runner._open(Rpc(), tmp_path, "session")
        assert failure.value.code == "closed"


async def test_antigravity_active_state_and_history_do_not_reload_the_trajectory(tmp_path):
    project = tmp_path / "workspace"
    project.mkdir()
    chat, target = "11111111-2222-4333-8444-555555555555", "work-session"
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    runner.aliases.put(project, chat, target)
    turn = _Turn(project, projects.pid(project.name), chat, "t", settings={"model": "active"},
                 context={"used": 10, "limit": 100})
    turn.client = SimpleNamespace()
    runner._remember_history(turn, [{"sessionUpdate": "user_message_chunk",
                                   "content": {"type": "text", "text": "Предыдущий запрос"}}])
    runner._turns[chat] = turn

    async def forbidden(*args, **kwargs):
        pytest.fail("An active Antigravity trajectory must not be loaded by a reader")

    runner._connect = forbidden
    state, history = await asyncio.gather(runner.state(project, chat, model="preview"),
                                         runner._history_items(project, target, None))
    assert state["settings"]["model"] == "active" and state["context"] == turn.context
    assert [row["text"] for row in history] == ["Предыдущий запрос"]


async def test_antigravity_ignores_saved_studio_mode(tmp_path):
    chat = "11111111-2222-4333-8444-555555555555"
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    runner.choices.update(chat, agent_mode="plan")
    methods = []

    class Rpc:
        inbox = asyncio.Queue()

        async def request(self, method, params, **kwargs):
            methods.append(method)
            if method == "session/new":
                return {"sessionId": "session", "configOptions": [
                    {"id": "mode", "category": "mode", "currentValue": "default",
                     "options": [{"value": "default"}, {"value": "plan"}]}]}
            return {"stopReason": "end_turn"}

        async def disconnect(self):
            pass

    async def connect(*args, **kwargs):
        return Rpc()

    runner._connect = connect
    turn = _Turn(tmp_path, projects.pid(tmp_path.name), chat, "t")
    runner._turns[chat] = turn
    await runner._run(turn, "Запрос", None, None, [])
    assert methods == ["session/new", "session/prompt"]
    assert "agent_mode" not in turn.settings and "modes" not in turn.settings


@pytest.mark.parametrize("warning, expected", [
    ("\n⚠ agent executor error: expected pending tool step at index 121, got status CORTEX_STEP_STATUS_CANCELED\n", "error"),
    ("⚠ Agent execution terminated due to error.", "error"),
    ("⚠ A single file was unavailable. All other checks passed.", "done"),
])
async def test_antigravity_executor_warning_overrides_end_turn(tmp_path, warning, expected):
    project = tmp_path / "workspace"
    project.mkdir()
    emitted = []
    runner = antigravity.AntigravityRunner(emitted.append, home=tmp_path)
    chat, target = "11111111-2222-4333-8444-555555555555", "work-session"

    class Rpc:
        inbox = asyncio.Queue()

        async def request(self, method, params, **kwargs):
            if method == "session/new":
                return {"sessionId": target}
            assert method == "session/prompt"
            for text in (warning[:8], warning[8:]):
                self.inbox.put_nowait({"method": "session/update", "params": {"sessionId": target, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})
            return {"stopReason": "end_turn"}

        async def disconnect(self):
            pass

    async def connect(*args, **kwargs):
        return Rpc()

    runner._connect = connect
    turn = _Turn(project, projects.pid(project.name), chat, "t")
    runner._turns[chat] = turn
    await runner._run(turn, "Проверь", None, None, [])
    assert turn.feed.text == warning
    assert emitted[-1]["e"]["status"] == expected


async def test_pi_prompt_waits_for_settled_after_retry_and_keeps_images(tmp_path):
    rpc = pi_agent.Client(["pi"], tmp_path, tmp_path)
    sent = asyncio.Event()
    image = {"type": "image", "mimeType": "image/png", "data": "AAAA"}

    async def call(method, **params):
        if method == "get_session_stats":
            return {"contextUsage": {"tokens": 10, "contextWindow": 100}}
        assert method == "prompt" and params == {"message": "проверка", "images": [image]}
        sent.set()
        return {"disposition": "started"}

    rpc.call = call
    task = asyncio.create_task(rpc.request("session/prompt", {
        "prompt": [{"type": "text", "text": "проверка"}, image]}))
    try:
        await sent.wait()
        rpc._event({"type": "message_end", "message": {"role": "assistant", "stopReason": "error"}})
        rpc._event({"type": "agent_end", "willRetry": True})
        assert not rpc.finished.done()
        assert rpc._event({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Готово"}}) == {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Готово"}}
        rpc._event({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}})
        rpc._event({"type": "agent_settled", "aborted": False})
        assert await task == {"stopReason": "end_turn"}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_pi_history_uses_active_branch_and_keeps_tool_result():
    data = {"leafId": "tool", "entries": [
        {"id": "user", "parentId": None, "message": {"role": "user", "content": "Проверь"}},
        {"id": "old", "parentId": "user", "message": {"role": "assistant", "content": "Другая ветка"}},
        {"id": "new", "parentId": "user", "message": {"role": "assistant", "content": [
            {"type": "toolCall", "id": "call", "name": "read", "arguments": {"path": "file.txt"}}]}},
        {"id": "tool", "parentId": "new", "message": {"role": "toolResult", "toolCallId": "call", "content": "Прочитано"}},
    ]}
    user, assistant = acp.normalize(pi_agent.history_updates(data))
    assert user["id"] == "msg_user" and user["text"] == "Проверь"
    assert assistant["text"] == "" and assistant["steps"][0]["text"] == "Прочитано"


async def test_pi_global_folder_filters_before_limit_and_preserves_a_rename(tmp_path, monkeypatch):
    import json

    project = tmp_path / "demo"
    project.mkdir()
    folder = tmp_path / "sessions"
    folder.mkdir()
    monkeypatch.setenv("PI_CODING_AGENT_SESSION_DIR", str(folder))
    monkeypatch.setattr(pi_agent.limits, "CHATS_MAX", 1)
    for i in range(3):
        (folder / f"{i}.jsonl").write_text(json.dumps({"type": "session", "cwd": str(tmp_path)}) + "\n")
    session = folder / "demo.jsonl"
    rows = [{"type": "session", "cwd": str(project)},
            {"type": "message", "message": {"role": "user", "content": "first"}},
            {"type": "session_info", "name": "new title"},
            {"type": "message", "message": {"role": "assistant", "content": "x" * 70000}}]
    session.write_text("".join(json.dumps(row) + "\n" for row in rows), "utf-8")
    runner = pi_agent.PiRunner(lambda _: None, home=tmp_path)
    items, complete = await runner.chat_listing(project)
    assert complete and [item["title"] for item in items] == ["new title"]
    assert pi_agent.session_available(tmp_path, project, "native:demo.jsonl")
    assert not pi_agent.session_available(tmp_path, tmp_path, "native:demo.jsonl")


async def test_pi_reading_history_and_state_leaves_the_original_untouched(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    monkeypatch.setenv("PI_CODING_AGENT_SESSION_DIR", str(tmp_path))
    original = tmp_path / "old.jsonl"
    before = (json.dumps({"type": "session", "cwd": str(tmp_path)}) + "\n").encode()
    original.write_bytes(before)
    opened = []

    class Rpc(pi_agent.Client):
        async def connect(self):
            pass

        async def call(self, method, **params):
            if method == "switch_session":
                path = Path(params["sessionPath"])
                assert path.read_bytes() == before
                opened.append(path)
                # Pi 1.10 добавляет служебную запись даже при простом чтении.
                with path.open("ab") as stream:
                    stream.write(b'{"type":"thinking_level_change"}\n')
            if method == "get_entries":
                return {"leafId": "a", "entries": [{"id": "a", "message": {"role": "user", "content": "Вопрос"}}]}
            return {"models": [], "levels": []}

    runner = pi_agent.PiRunner(lambda _: None, home=tmp_path, find_cli=lambda: ["pi"], factory=Rpc)
    try:
        [row] = await runner.chats(tmp_path)
        history = await runner.history(tmp_path, row["chat"], None, 10)
        assert history["items"][0]["text"] == "Вопрос" and original.read_bytes() == before
        await runner.state(tmp_path, row["chat"])
        assert original.read_bytes() == before and len(opened) == 2
        assert all(not path.parent.exists() for path in opened)
    finally:
        await runner.close()
