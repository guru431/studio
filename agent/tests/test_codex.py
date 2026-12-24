"""Контракт Codex app-server ↔ мост: реальных моделей, сети и профиля владельца здесь нет."""

import asyncio
import os
from pathlib import Path

import pytest

from studio_agent import codex, codex_rpc, metadata, projects
from studio_agent.errors import Refused
from studio_agent.turns import _Turn
from turn_events import asking, bare

CHAT = "11111111-2222-4333-8444-555555555555"
THREAD = "01999999-2222-7333-8444-555555555555"
EPHEMERAL = "01999999-2222-7333-8444-666666666666"
FORK = "01999999-2222-7333-8444-777777777777"


class FakeRpc:
    def __init__(self, factory, path, cwd):
        self.factory, self.cwd = factory, cwd
        self.inbox = asyncio.Queue()
        self.closed = False

    async def connect(self):
        pass

    async def disconnect(self):
        self.closed = True
        for thread in [key for key, writer in self.factory.writers.items() if writer is self]:
            del self.factory.writers[thread]

    async def request(self, method, params):
        self.factory.calls.append((method, params))
        if method == "thread/read":
            if self.factory.read_error is not None:
                raise self.factory.read_error
            if params["threadId"] != THREAD or not self.factory.exists:
                raise codex_rpc.RpcError(not_found=True)
            return {"thread": {"id": THREAD, "cwd": str(self.factory.project), "turns": self.factory.turns,
                               "historyMode": self.factory.history_mode}}
        if method in ("thread/start", "thread/resume", "thread/fork"):
            ephemeral = params.get("ephemeral", False)
            target = EPHEMERAL if ephemeral else FORK if method == "thread/fork" else THREAD
            if (writer := self.factory.writers.get(target)) is not None and writer is not self:
                raise codex_rpc.RpcError(writer_active=True, method=method, code=-32600)
            self.factory.writers[target] = self
            if not ephemeral:
                self.factory.exists = True
            return {"thread": {"id": target, "cwd": str(self.factory.project), "ephemeral": ephemeral},
                    "model": params.get("model", "codex-test"),
                    "reasoningEffort": "high", "sandbox": {"type": {"read-only": "readOnly",
                        "danger-full-access": "dangerFullAccess"}.get(params.get("sandbox"), "workspaceWrite")},
                    "approvalPolicy": params.get("approvalPolicy", "on-request")}
        if method == "turn/start":
            self.inbox.put_nowait({"method": "item/agentMessage/delta", "params": {"threadId": THREAD, "delta": "Ответ"}})
            self.inbox.put_nowait({"id": 91, "method": self.factory.ask,
                                  "params": {"threadId": THREAD, "turnId": "turn1", "itemId": "step1",
                                             "command": "git status", **self.factory.ask_params}})
            return {"turn": {"id": "turn1"}}
        if method in ("thread/revert", "thread/rollback"):
            assert self.factory.writers[THREAD] is self
            if method == "thread/revert":
                assert params["beforeTurnId"] == self.factory.turns[-1]["id"]
            else:
                assert params["numTurns"] == 1
            self.factory.turns = self.factory.turns[:-1]
            return {}
        if method == "turn/steer":
            return {"turnId": "turn1"}
        if method == "turn/interrupt":
            self.done("interrupted")
            return {}
        if method == "thread/list":
            return {"data": [{"id": THREAD, "cwd": str(self.factory.project), "preview": "Тест", "createdAt": 1,
                              "updatedAt": 2}, {"id": CHAT, "cwd": str(self.cwd / "other")}], "nextCursor": None}
        if method == "model/list":
            if self.factory.read_error is not None:
                raise self.factory.read_error
            return {"data": [{"model": "codex-test", "displayName": "Codex", "supportedReasoningEfforts": [],
                              "isDefault": True, "defaultReasoningEffort": "high"}]}
        if method == "config/read":
            return {"config": {"model": "codex-test", "model_reasoning_effort": "high"}}
        if method in ("thread/name/set", "thread/archive"):
            if self.factory.manage_error is not None:
                raise self.factory.manage_error
            return {}
        if method == "thread/unsubscribe":
            if self.factory.writers.get(params["threadId"]) is self:
                del self.factory.writers[params["threadId"]]
            return {}
        raise AssertionError(method)

    def done(self, status="completed"):
        self.inbox.put_nowait({"method": "turn/completed", "params": {"threadId": THREAD,
                                                                      "turn": {"id": "turn1", "status": status}}})

    async def send(self, frame):
        self.factory.replies.append(frame)
        self.done()


class Factory:
    def __init__(self, project):
        self.project = project
        self.calls, self.replies, self.clients, self.turns = [], [], [], []
        self.exists = False
        self.history_mode = None
        self.read_error = None
        self.manage_error = None
        self.ask = "item/commandExecution/requestApproval"
        self.ask_params = {}
        self.writers = {}

    def __call__(self, path, cwd):
        client = FakeRpc(self, path, cwd)
        self.clients.append(client)
        return client


@pytest.fixture
def runner(home):
    project = home / "demo"
    project.mkdir()
    factory = Factory(project)
    sent = []
    runner = codex.CodexRunner(sent.append, home=home, find_cli=lambda: Path("codex.exe"), factory=factory)
    runner.catalog = {"version": "test", "models": [], "efforts": []}
    runner.sent, runner.fake, runner.project = sent, factory, project
    return runner


async def test_rename_and_delete_use_codex_thread_methods(runner):
    """07:I8: своё название — `thread/name/set`, «Удалить» — штатный архив `thread/archive`; thread не этого проекта
    или его нет — `not_found`; Codex без метода — `unsupported`."""
    runner.fake.exists = True
    await runner.rename_chat(runner.project, THREAD, "Своё название")
    await runner.delete_chat(runner.project, THREAD)
    assert [c for c in runner.fake.calls if c[0] in ("thread/name/set", "thread/archive")] == [
        ("thread/name/set", {"threadId": THREAD, "name": "Своё название"}), ("thread/archive", {"threadId": THREAD})]
    runner.fake.manage_error = codex_rpc.RpcError(method="thread/name/set", code=-32601)
    with pytest.raises(Refused) as e:
        await runner.rename_chat(runner.project, THREAD, "Ещё")
    assert e.value.code == "unsupported"
    runner.fake.exists = False
    with pytest.raises(Refused) as e:
        await runner.delete_chat(runner.project, THREAD)
    assert e.value.code == "not_found"


@pytest.mark.parametrize(("mode", "method"), [("paginated", "thread/revert"), (None, "thread/rollback")])
async def test_message_revert_checks_the_last_turn_and_keeps_its_thread(runner, mode, method):
    runner.fake.exists = True
    runner.fake.history_mode = mode
    earlier = {"id": "t0", "status": "completed", "items": [
        {"type": "userMessage", "id": "m0", "content": [{"type": "text", "text": "first"}]}]}
    latest = {"id": "t1", "status": "completed", "items": [
        {"type": "userMessage", "id": "m1", "content": [{"type": "text", "text": "second"}]}]}
    runner.fake.turns = [earlier, latest]
    history = await runner.history(runner.project, THREAD, None, 12)
    assert [row["id"] for row in history["items"] if row.get("editable")] == ["m1"]
    with pytest.raises(Refused) as error:
        await runner.delete_prompt(runner.project, THREAD, "m0")
    assert error.value.code == "conflict"
    assert runner.fake.turns == [earlier, latest]
    runner.start(runner.project, "project", THREAD, "corrected", None, None, replace_message_id="m1")
    turn = runner._turns[THREAD]
    rid = await asking(runner)
    runner.answer("project", THREAD, rid, "allow", None, None)
    await turn.task
    methods = [name for name, _ in runner.fake.calls]
    assert methods.count(method) == 1 and methods.index(method) < methods.index("turn/start")
    started = next(data for name, data in runner.fake.calls if name == "turn/start")
    assert started["threadId"] == THREAD and started["input"] == [{"type": "text", "text": "corrected"}]
    assert runner.fake.turns == [earlier]
    await runner.delete_prompt(runner.project, THREAD, "m0")
    assert runner.fake.turns == []


async def test_question_ids_distinguish_identical_text(runner):
    runner.fake.ask = "item/tool/requestUserInput"
    runner.fake.ask_params = {"questions": [{"id": key, "question": "Как?", "options": []}
                                            for key in ("first", "second")]}
    runner.start(runner.project, "project", CHAT, "вопрос", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        card = runner._turns[CHAT].asks[rid].event
        assert [q["id"] for q in card["questions"]] == ["first", "second"]
        runner.answer("project", CHAT, rid, "allow", None, {"first": "A", "second": "B"})
        await task
        assert runner.fake.replies[-1]["result"] == {"answers": {
            "first": {"answers": ["A"]}, "second": {"answers": ["B"]}}}
    finally:
        if not task.done():
            await runner.stop("project", CHAT)
            await task


async def test_project_mcp_and_full_access_reviews_survive_thread_resume(runner, home):
    from studio_agent import mcp
    config = {'mcpServers': {'remote': {'type': 'http', 'url': 'https://mcp.example.com/mcp',
                                      'headers': {'Authorization': 'Bearer private'}}}}
    mcp.save(home, runner.project, 'codex', config)
    for access in ('danger-full-access', None):
        runner.start(runner.project, 'project', CHAT, 'Hello', None, None, access=access)
        task = runner._turns[CHAT].task
        try:
            rid = await asking(runner)
            runner.answer('project', CHAT, rid, 'allow', None, None)
            await task
        finally:
            if not task.done():
                await runner.stop('project', CHAT); await task
    starts = [p for method, p in runner.fake.calls if method in ('thread/start', 'thread/resume')]
    assert len(starts) == 2
    assert all(p['config'] == mcp.codex(config) for p in starts)
    assert [method for method, _ in runner.fake.calls if method in ('thread/start', 'thread/resume')] == [
        'thread/start', 'thread/resume']
    turns = [p for method, p in runner.fake.calls if method == 'turn/start']
    assert len(turns) == 2
    for params in starts + turns:
        assert params['approvalPolicy'] == 'on-request'
        assert params['approvalsReviewer'] == 'auto_review'
    assert all(p['sandbox'] == 'danger-full-access' for p in starts)
    assert all(p['sandboxPolicy'] == {'type': 'dangerFullAccess'} for p in turns)


@pytest.mark.parametrize("questions", [
    [{"question": "missing"}], [{"id": 1, "question": "numeric"}],
    [{"id": "same", "question": "A"}, {"id": "same", "question": "B"}]])
async def test_malformed_question_ids_are_rejected_before_showing_a_card(runner, questions):
    runner.fake.ask = "item/tool/requestUserInput"
    runner.fake.ask_params = {"questions": questions}
    runner.start(runner.project, "project", CHAT, "вопрос", None, None)
    await runner._turns[CHAT].task
    assert not any(frame["e"]["k"] == "ask" for frame in runner.sent)
    assert runner.fake.replies[-1]["error"]["code"] == -32602


async def test_state_uses_selected_model_default_when_response_omits_model_and_effort(runner, monkeypatch):
    original = FakeRpc.request

    async def request(self, method, params):
        data = await original(self, method, params)
        if method in ("thread/start", "thread/fork"):
            data.pop("model", None)
            data.pop("reasoningEffort", None)
        return data

    monkeypatch.setattr(FakeRpc, "request", request)
    result = await runner.state(runner.project, CHAT, model="codex-test")
    assert result["settings"]["model"] == "codex-test"
    assert result["settings"]["effort"] == "high"


async def test_native_fork_releases_only_its_own_writer(runner):
    runner.fake.exists = True
    result = await runner.fork_chat(runner.project, THREAD)
    assert result["chat"] != THREAD and result["draft"] == ""
    assert runner.aliases.target(runner.project, result["chat"]) == FORK
    assert FORK not in runner.fake.writers
    assert ("thread/unsubscribe", {"threadId": FORK}) in runner.fake.calls
    assert not any(method == "thread/resume" for method, _ in runner.fake.calls)


async def test_fork_before_selected_user_turn_verifies_cutoff(runner, monkeypatch):
    runner.fake.exists = True
    runner.fake.turns = [
        {"id": "turn-one", "status": "completed", "items": [{"id": "user-one", "type": "userMessage", "content": [{"type": "text", "text": "one"}]}]},
        {"id": "turn-two", "status": "completed", "items": [{"id": "user-two", "type": "userMessage", "content": [{"type": "text", "text": "two"}]}]}]
    original = FakeRpc.request

    async def request(self, method, params):
        if method == "thread/read" and params["threadId"] == FORK:
            return {"thread": {"cwd": str(runner.project), "turns": runner.fake.turns[:1]}}
        return await original(self, method, params)

    monkeypatch.setattr(FakeRpc, "request", request)
    result = await runner.fork_chat(runner.project, THREAD, "user-two")
    assert result["draft"] == "two"
    assert any(method == "thread/fork" and params.get("lastTurnId") == "turn-one" for method, params in runner.fake.calls)
    assert FORK not in runner.fake.writers
    assert len(runner.fake.turns) == 2


async def test_codex_cannot_silently_drop_messages_before_a_mid_turn_fork(runner):
    runner.fake.exists = True
    runner.fake.turns = [{"id": "turn-one", "items": [
        {"id": "first", "type": "userMessage", "content": [{"type": "text", "text": "first"}]},
        {"id": "steered", "type": "userMessage", "content": [{"type": "text", "text": "steered"}]}]}]
    with pytest.raises(Refused, match="unsupported"):
        await runner.fork_chat(runner.project, THREAD, "steered")
    assert not any(method == "thread/fork" for method, _ in runner.fake.calls)
    assert codex.normalize(runner.fake.turns)[1]["forkable"] is False


async def test_codex_queue_starts_a_new_turn_after_completion(runner, monkeypatch):
    pid = projects.pid(runner.project.name)
    delivered = asyncio.Event()
    original_emit = runner.emit

    def emit(frame):
        original_emit(frame)
        if frame["e"]["k"] == "followup_sent":
            delivered.set()

    runner.emit = emit
    runner.start(runner.project, pid, CHAT, "first", None, None)
    task = runner._turns[CHAT].task
    first = await asking(runner)
    queued = await runner.steer(pid, CHAT, "second", [], mode="queue")
    # Пока ход ждёт ответа, каталог успевает закрыться. Ход и правка очереди остаются доступны.
    monkeypatch.setattr(metadata, "RPC_IDLE_SEC", 0)
    await runner._metadata(runner.project, "model/list", {})
    await runner._meta._idle
    assert runner.fake.clients[-1].closed and not runner._turns[CHAT].client.rpc.closed
    await runner.edit_queue(pid, CHAT, queued["id"], 1, "corrected")
    assert len([1 for method, _ in runner.fake.calls if method == "turn/start"]) == 1
    runner.answer(pid, CHAT, first, "allow", None, None)
    await asyncio.wait_for(delivered.wait(), 2)
    second = await asking(runner)
    runner.answer(pid, CHAT, second, "allow", None, None)
    await task
    starts = [params for method, params in runner.fake.calls if method == "turn/start"]
    assert len(starts) == 2 and starts[1]["input"] == [{"type": "text", "text": "corrected"}]
    assert runner.sent[-1]["e"]["status"] == "done"


async def test_new_thread_mapping_resume_and_permission_snapshot(runner, home):
    pid = projects.pid(runner.project.name)
    now = 100.0
    runner.monotonic = lambda: now
    runner.start(runner.project, pid, CHAT, "Привет", "model-test", "high")
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    runner._notification(runner._turns[CHAT], "item/reasoning/textDelta", {"delta": "внутреннее рассуждение"})
    running, snapshot = await runner.watch(pid, CHAT)
    assert running and snapshot[0]["e"]["text"] == "Ответ"
    assert snapshot[0]["e"]["asks"][0]["tool"] == "Shell"
    assert snapshot[0]["e"]["activity"] == {"state": "waiting"}
    assert runner.activity() == [{"project": pid, "chat": CHAT, "running": True, "asking": True, "model": "model-test"}]
    now = 101.5
    runner.answer(pid, CHAT, rid, "always", None, None)
    await task
    assert runner.fake.replies == [{"id": 91, "result": {"decision": "acceptForSession"}}]
    assert runner.sent[-1]["e"] == {"k": "done", "status": "done", "turn_ms": 1500, "session_ms": 1500}
    assert [f["e"]["state"] for f in runner.sent if f["e"]["k"] == "activity"] == [
        "thinking", "responding", "waiting", "thinking"]
    assert not runner.live() and runner.fake.clients[0].closed
    assert codex.Aliases(home).target(runner.project, CHAT) == THREAD
    assert "Привет" not in (home / "codex-chats.json").read_text("utf-8")

    # После перезапуска моста та же вкладка продолжает настоящий thread, модель и усилие не теряются.
    again = codex.CodexRunner(runner.sent.append, home=home, find_cli=lambda: Path("codex.exe"), factory=runner.fake)
    now = 200.0
    again.monotonic = lambda: now
    again.start(runner.project, pid, CHAT, "Дальше", None, None)
    task = again._turns[CHAT].task
    rid = await asking(again)
    now = 200.25
    again.answer(pid, CHAT, rid, "deny", None, None)
    await task
    assert runner.sent[-1]["e"] == {"k": "done", "status": "done", "turn_ms": 250, "session_ms": 1750}
    assert len([m for m, _ in runner.fake.calls if m == "thread/start"]) == 1
    assert ("thread/resume", {"threadId": THREAD, "excludeTurns": True, "cwd": str(runner.project),
                              "model": "model-test"}) in runner.fake.calls
    assert [p for m, p in runner.fake.calls if m == "turn/start"][-1]["effort"] == "high"


async def test_native_activity_tracks_reasoning_tools_and_response_without_reasoning_text(runner):
    pid = projects.pid(runner.project.name)
    t = _Turn(runner.project, pid, CHAT, "turn1")
    runner._turns[CHAT] = t
    runner._notification(t, "item/started", {"item": {"id": "r1", "type": "reasoning"}})
    runner._notification(t, "item/reasoning/textDelta", {"delta": "не показывать рассуждение"})
    runner._notification(t, "item/agentMessage/delta", {"delta": "Проверяю"})
    item = {"id": "step1", "type": "commandExecution", "command": "git status", "cwd": str(runner.project)}
    runner._notification(t, "item/started", {"item": item})
    running, [snapshot] = await runner.watch(pid, CHAT)
    assert running and snapshot["e"]["activity"] == {"state": "tool", "tool": "Shell"}
    runner._notification(t, "item/completed", {"item": {**item, "aggregatedOutput": "ok", "status": "completed"}})
    runner._notification(t, "item/started", {"item": {"id": "answer", "type": "agentMessage"}})
    runner._notification(t, "item/agentMessage/delta", {"delta": "Готово"})
    activities = [f["e"] for f in runner.sent if f["e"]["k"] == "activity"]
    assert activities == [{"k": "activity", "state": "thinking"}, {"k": "activity", "state": "responding"},
                          {"k": "activity", "state": "tool", "tool": "Shell"},
                          {"k": "activity", "state": "thinking"}, {"k": "activity", "state": "responding"}]
    assert t.feed.text == "Проверяю\n\nГотово" and t.feed.steps[0]["text"] == "ok"
    assert all("не показывать" not in str(frame) for frame in runner.sent)
    del runner._turns[CHAT]


async def test_access_and_context_use_native_policy_and_last_request(runner):
    runner.now = lambda: 1800000000
    at = 100.0
    runner.monotonic = lambda: at
    pid = projects.pid(runner.project.name)
    runner.start(runner.project, pid, CHAT, "Задание", None, None, access="read-only")
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    start = next(p for method, p in runner.fake.calls if method == "thread/start")
    assert start["sandbox"] == "read-only" and start["approvalPolicy"] == "on-request"
    t = runner._turns[CHAT]
    runner._notification(t, "thread/tokenUsage/updated", {"turnId": "previous-turn", "tokenUsage": {
        "last": {"totalTokens": 32000}, "total": {"totalTokens": 900000}, "modelContextWindow": 128000}})
    _, snapshot = await runner.watch(pid, CHAT)
    assert snapshot[0]["e"]["context"] == {"used": 32000, "limit": 128000, "percent": 25,
                                          "usage": {"total": 900000},
                                          "cache": {"updated_at": 1800000000, "model": "codex-test"}}
    assert "turn_tokens" not in snapshot[0]["e"]
    runner.now = lambda: 1800000060
    runner._notification(t, "thread/tokenUsage/updated", {"tokenUsage": {
        "last": {"totalTokens": 32000}, "total": {"totalTokens": 900000}, "modelContextWindow": 128000}})
    assert t.context["cache"]["updated_at"] == 1800000000
    at += 2.0
    for cumulative, output in ((932000, 10200), (932000, 10200), (964000, 10400)):
        runner._notification(t, "thread/tokenUsage/updated", {"turnId": t.client.turn, "tokenUsage": {
            "last": {"totalTokens": 32000, "outputTokens": 200},
            "total": {"totalTokens": cumulative, "outputTokens": output}, "modelContextWindow": 128000}})
    assert t.context["cache"]["updated_at"] == 1800000060
    assert snapshot[0]["e"]["settings"]["access"] == "read-only"
    _, [live] = await runner.watch(pid, CHAT)
    assert live["e"]["turn_tokens"] == 64000
    assert (live["e"]["turn_output_tokens"], live["e"]["token_elapsed_ms"]) == (400, 2000)
    at += 2.0
    runner.answer(pid, CHAT, rid, "deny", None, None)
    await task
    assert [f["e"]["turn_tokens"] for f in runner.sent if "turn_tokens" in f["e"]] == [32000, 64000, 64000]
    assert (runner.sent[-1]["e"]["turn_output_tokens"], runner.sent[-1]["e"]["turn_ms"]) == (400, 4000)
    assert runner.choices.details(CHAT)["context"]["used"] == 32000


async def test_reading_existing_chat_state_does_not_hold_its_writer(runner):
    runner.fake.exists = True
    await asyncio.to_thread(runner.aliases.put, runner.project, CHAT, THREAD)
    try:
        state = await runner.state(runner.project, CHAT)
        assert state["settings"]["model"] == "codex-test"
        assert THREAD not in runner.fake.writers
        assert EPHEMERAL not in runner.fake.writers
        assert not any(method == "turn/start" for method, _ in runner.fake.calls)
        pid = projects.pid(runner.project.name)
        runner.start(runner.project, pid, CHAT, "Продолжить", None, None)
        task = runner._turns[CHAT].task
        rid = await asking(runner)
        runner.answer(pid, CHAT, rid, "deny", None, None)
        await task
        assert bare(runner.sent[-1]["e"]) == {"k": "done", "status": "done"}
        assert any(method == "thread/resume" for method, _ in runner.fake.calls)
    finally:
        await runner.close(final=True)


async def test_state_uses_a_temporary_copy_even_when_another_client_owns_the_chat(runner):
    runner.fake.exists = True
    external = runner.fake(Path("codex.exe"), runner.project)
    await external.request("thread/resume", {"threadId": THREAD})
    await asyncio.to_thread(runner.aliases.put, runner.project, CHAT, THREAD)
    try:
        state = await runner.state(runner.project, CHAT)
        assert state["settings"]["model"] == "codex-test"
        assert runner.fake.writers.get(THREAD) is external and EPHEMERAL not in runner.fake.writers
        runner.start(runner.project, "a" * 16, CHAT, "Задание", None, None)
        await runner._turns[CHAT].task
        assert "занят другим процессом Codex" in runner.sent[-1]["e"]["message"]
    finally:
        await runner.close(final=True)
        await external.disconnect()


async def test_temporary_state_writer_is_released_after_catalog_failure(runner, monkeypatch):
    runner.fake.exists = True
    await asyncio.to_thread(runner.aliases.put, runner.project, CHAT, THREAD)
    previous = runner._metadata
    async def failing(project, method, params):
        if method == "model/list":
            raise codex_rpc.RpcError()
        return await previous(project, method, params)
    monkeypatch.setattr(runner, "_metadata", failing)
    try:
        with pytest.raises(codex_rpc.RpcError):
            await runner.state(runner.project, CHAT)
        assert not runner.fake.writers
    finally:
        await runner.close(final=True)


async def test_state_uses_ephemeral_start_when_codex_cannot_fork_rollout(runner, monkeypatch):
    runner.fake.exists = True
    await asyncio.to_thread(runner.aliases.put, runner.project, CHAT, THREAD)
    runner.choices.update(CHAT, model="codex-test", effort="high", access="read-only", context={"used": 42})
    external = runner.fake(Path("codex.exe"), runner.project)
    await external.request("thread/resume", {"threadId": THREAD})
    previous = runner._metadata

    async def metadata(project, method, params):
        if method == "thread/fork":
            raise codex_rpc.RpcError(method=method, code=-32603)
        return await previous(project, method, params)

    monkeypatch.setattr(runner, "_metadata", metadata)
    try:
        state = await runner.state(runner.project, CHAT)
        assert state["settings"]["model"] == "codex-test"
        assert state["settings"]["effort"] == "high"
        assert state["settings"]["access"] == "read-only"
        assert state["context"] == {"used": 42}
        assert runner.fake.writers == {THREAD: external}
        assert runner.fake.calls.count(("thread/start", {"cwd": str(runner.project), "ephemeral": True,
            "model": "codex-test", "sandbox": "read-only", "approvalPolicy": "on-request"})) == 1
        assert not any(method == "turn/start" for method, _ in runner.fake.calls)
    finally:
        await runner.close(final=True)
        await external.disconnect()


@pytest.mark.parametrize("data", [{}, {"thread": None}, {"thread": []}])
async def test_state_refuses_invalid_thread_metadata_without_opening_a_writer(runner, monkeypatch, data):
    previous = runner._metadata

    async def metadata(project, method, params):
        if method == "thread/read":
            return data
        return await previous(project, method, params)

    monkeypatch.setattr(runner, "_metadata", metadata)
    with pytest.raises(Refused, match="unsupported"):
        await runner.state(runner.project, CHAT)
    assert not runner.fake.calls


async def test_images_are_codex_input_items_without_local_files(runner):
    from test_image_input import PNG
    pid = projects.pid(runner.project.name)
    for text in ("", "Что на скрине?"):
        runner.start(runner.project, pid, CHAT, text, None, None, images=[PNG])
        task = runner._turns[CHAT].task
        rid = await asking(runner)
        runner.answer(pid, CHAT, rid, "deny", None, None)
        await task
        content = [p for m, p in runner.fake.calls if m == "turn/start"][-1]["input"]
        assert content == [{"type": "image", "url": "data:image/png;base64," + PNG["data"]}] + (
            [{"type": "text", "text": text}] if text else [])
    assert list(runner.project.iterdir()) == []


async def test_stop_pending_question_and_close_prevent_new_turns(runner):
    runner.fake.ask = "item/tool/requestUserInput"
    runner.fake.ask_params = {"questions": [{"id": "q1", "question": "Как?", "header": "Выбор", "options": []}]}
    runner.start(runner.project, "a" * 16, CHAT, "Задание", None, None)
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    with pytest.raises(Refused, match="gone"):
        runner.answer("b" * 16, CHAT, rid, "allow", None, {"Как?": "Так"})
    runner.answer("a" * 16, CHAT, rid, "allow", None, {"Как?": "Так"})
    await task
    assert runner.fake.replies[-1] == {"id": 91, "result": {"answers": {"q1": {"answers": ["Так"]}}}}

    runner.start(runner.project, "a" * 16, CHAT, "Ещё", None, None)
    task = runner._turns[CHAT].task
    await asking(runner)
    await runner.stop("a" * 16, CHAT)
    await task
    assert runner.sent[-1]["e"]["status"] == "stopped"
    assert ("turn/interrupt", {"threadId": THREAD, "turnId": "turn1"}) in runner.fake.calls
    await runner.close(hold=True)
    with pytest.raises(Refused, match="busy"):
        runner.start(runner.project, "a" * 16, CHAT, "Нельзя", None, None)


@pytest.mark.parametrize("status, expected", [("interrupted", "stopped"), ("failed", "error"),
                                              ("unknown", "error"), (None, "error")])
async def test_remote_terminal_status_never_reports_success_or_runs_queue(runner, status, expected):
    runner.start(runner.project, "project", CHAT, "Задание", None, None)
    task = runner._turns[CHAT].task
    await asking(runner)
    queued = await runner.steer("project", CHAT, "Дальше", [], mode="queue")
    runner.fake.clients[-1].done(status)
    await task
    done = runner.sent[-1]["e"]
    assert done["status"] == expected
    assert done["unsent"] == [{"id": queued["id"], "text": "Дальше"}]
    assert len([method for method, _ in runner.fake.calls if method == "turn/start"]) == 1
    assert not runner.live()
    assert any(frame["e"]["k"] == "asked" for frame in runner.sent)


def test_history_uses_completion_time_of_answer():
    turns = [{"startedAt": 1000, "completedAt": 1030, "items": [
        {"id": "request", "type": "userMessage", "content": [{"type": "text", "text": "Hi"}]},
        {"id": "reply", "type": "agentMessage", "text": "Done", "startedAtMs": 1001000, "completedAtMs": 1029000},
    ]}]
    user, answer = codex.normalize(turns)
    assert user["time"] == 1000
    assert answer["time"] == 1030
    del turns[0]["completedAt"]
    assert codex.normalize(turns)[1]["time"] == 1029


async def test_history_and_lists_cannot_cross_project_and_alias_survives(runner):
    runner.fake.exists = True
    runner.fake.turns = [{"id": "turn1", "items": [
        {"id": "u1", "type": "userMessage", "content": [{"type": "text", "text": "Вопрос"}]},
        {"id": "s1", "type": "commandExecution", "command": "git status", "cwd": str(runner.project),
         "status": "completed", "aggregatedOutput": "clean"},
        {"id": "a1", "type": "agentMessage", "text": "Ответ"}]}]
    await asyncio.to_thread(runner.aliases.put, runner.project, CHAT, THREAD)
    items = await runner.chats(runner.project)
    assert len(items) == 1 and items[0]["chat"] == CHAT and items[0]["tag"] == "studio"
    history = await runner.history(runner.project, CHAT, None, 1)
    assert history["start"] == 1 and history["total"] == 2
    assert history["items"][0]["steps"][0]["text"] == "clean" and history["items"][0]["text"] == "Ответ"
    with pytest.raises(Refused, match="not_found"):
        await runner.history(runner.project.parent, CHAT, None, 10)
    await runner.close(final=True)
    assert all(c.closed for c in runner.fake.clients)


async def test_unknown_server_request_is_rejected_without_granting_permissions(runner):
    runner.fake.ask = "unknown/request"
    runner.start(runner.project, "a" * 16, CHAT, "Задание", None, None)
    await runner._turns[CHAT].task
    assert runner.fake.replies[0]["error"]["code"] == -32601
    assert not any(f["e"]["k"] == "ask" for f in runner.sent)


async def test_missing_codex_finishes_without_using_claude(runner):
    runner.find_codex = lambda: None
    runner.start(runner.project, "a" * 16, CHAT, "Задание", None, None)
    await runner._turns[CHAT].task
    assert bare(runner.sent[-1]["e"]) == {"k": "done", "status": "error", "message": "Codex не найден на компьютере", "not_started": True}
    assert not runner.fake.calls


async def test_read_error_does_not_silently_start_a_new_conversation(runner):
    runner.fake.read_error = codex_rpc.RpcError()
    runner.start(runner.project, "a" * 16, CHAT, "Продолжить", None, None)
    await runner._turns[CHAT].task
    assert runner.sent[-1]["e"]["status"] == "error"
    assert not any(m in ("thread/start", "turn/start") for m, _ in runner.fake.calls)
    with pytest.raises(codex_rpc.RpcError):
        await runner.history(runner.project, CHAT, None, 10)


async def test_probe_reports_a_failure_even_with_a_saved_catalog(runner, monkeypatch):
    monkeypatch.setattr(codex_rpc, "version", lambda path: "test")
    assert await runner.probe(str(runner.project)) is True
    assert runner.catalog["models"] == [{"id": "codex-test", "label": "Codex", "efforts": []}]
    runner.fake.read_error = codex_rpc.RpcError()
    assert await runner.probe(str(runner.project)) is False
    assert runner.catalog["models"] == [{"id": "codex-test", "label": "Codex", "efforts": []}]
    await runner.close(final=True)


async def test_probe_keeps_models_with_missing_or_malformed_effort_options(runner, monkeypatch):
    monkeypatch.setattr(codex_rpc, "version", lambda path: "test")
    original_request = FakeRpc.request

    async def request(rpc, method, params):
        if method == "model/list":
            return {"data": [None, {"model": "default", "supportedReasoningEfforts": None},
                             {"model": "fixed", "supportedReasoningEfforts": {"reasoningEffort": "low"}},
                             {"model": "tunable", "supportedReasoningEfforts": [
                                 None, {"reasoningEffort": []}, {"reasoningEffort": "high"}]}]}
        return await original_request(rpc, method, params)

    monkeypatch.setattr(FakeRpc, "request", request)
    assert await runner.probe(str(runner.project))
    assert [row["id"] for row in runner.models] == ["default", "fixed", "tunable"]
    assert runner.efforts == ["high"]


async def test_persistent_follows_the_model_on_start_resume_and_switch(runner, monkeypatch):
    monkeypatch.setattr(codex_rpc, "version", lambda path: "test")
    original = FakeRpc.request

    async def request(rpc, method, params):
        if method == "model/list":
            return {"data": [{"model": model, "defaultReasoningEffort": "high",
                              "supportedReasoningEfforts": [{"reasoningEffort": e} for e in levels]}
                             for model, levels in [("long", ["persistent", "high", "unknown", "persistent"]),
                                                   ("short", ["high"])]]}
        return await original(rpc, method, params)

    monkeypatch.setattr(FakeRpc, "request", request)
    assert await runner.probe(runner.project)
    assert runner.efforts == ["high", "persistent"]
    assert runner.catalog["efforts"] == ["high"]  # старые серверы принимают hello
    assert [m["efforts"] for m in runner.catalog["models"]] == [["high", "persistent"], ["high"]]
    with pytest.raises(Refused, match="invalid"):
        await runner.state(runner.project, CHAT, "short", "persistent")
    pid = projects.pid(runner.project.name)
    for model, effort, expected in [("long", "persistent", "persistent"), (None, None, "persistent"),
                                     ("short", None, "high")]:
        state = await runner.state(runner.project, CHAT, model, effort)
        assert state["settings"]["effort"] == expected
        runner.start(runner.project, pid, CHAT, "test", model, effort)
        task = runner._turns[CHAT].task
        runner.answer(pid, CHAT, await asking(runner), "allow", None, None)
        await task
        assert runner.sent[-1]["e"]["status"] == "done"
    starts = [p for method, p in runner.fake.calls if method == "turn/start"]
    assert [p.get("effort") for p in starts] == ["persistent", "persistent", None]
    assert runner.choices.get(CHAT) == ("short", None)
    await runner.close(final=True)


async def test_global_persistent_is_overridden_for_an_incompatible_model(runner, monkeypatch):
    """Codex 0.177.1 возвращает глобальное усилие даже для модели, у которой его нет в model/list."""
    monkeypatch.setattr(codex_rpc, "version", lambda path: "test")
    original = FakeRpc.request

    async def request(rpc, method, params):
        data = await original(rpc, method, params)
        if method == "model/list":
            data["data"][0]["supportedReasoningEfforts"] = [{"reasoningEffort": "high"}]
        if method == "config/read":
            data["config"]["model_reasoning_effort"] = "persistent"
        if method == "thread/start":
            data["reasoningEffort"] = "persistent"
        return data

    monkeypatch.setattr(FakeRpc, "request", request)
    assert await runner.probe(runner.project)
    assert runner.catalog["defaults"]["effort"] == "high"
    state = await runner.state(runner.project, CHAT)
    assert state["settings"]["effort"] == "high"
    pid = projects.pid(runner.project.name)
    runner.start(runner.project, pid, CHAT, "test", None, None)
    task = runner._turns[CHAT].task
    runner.answer(pid, CHAT, await asking(runner), "allow", None, None)
    await task
    assert [p["effort"] for method, p in runner.fake.calls if method == "turn/start"] == ["high"]
    assert runner.choices.get(CHAT) == (None, None)
    await runner.close(final=True)


async def test_probe_reads_new_models_without_replacing_metadata_or_an_active_turn(runner, monkeypatch):
    monkeypatch.setattr(codex_rpc, "version", lambda path: "test")
    available = ["codex-test"]
    original_connect, original_request = FakeRpc.connect, FakeRpc.request

    async def connect(rpc):
        rpc.cached_models = list(available)
        await original_connect(rpc)

    async def request(rpc, method, params):
        if method == "model/list":
            return {"data": [{"model": model, "displayName": model,
                              "supportedReasoningEfforts": []} for model in rpc.cached_models]}
        return await original_request(rpc, method, params)

    monkeypatch.setattr(FakeRpc, "connect", connect)
    monkeypatch.setattr(FakeRpc, "request", request)
    await runner._metadata(runner.project, "model/list", {"limit": 50})
    metadata_client = runner._meta.client
    runner.start(runner.project, "a" * 16, CHAT, "Тест", None, None)
    try:
        rid = await asking(runner)
        turn = runner._turns[CHAT]
        turn_client = turn.client.rpc
        available.extend(["gpt-6.2-sol", "gpt-6.2-astra"])
        assert await runner.probe(str(runner.project))
        assert [model["id"] for model in runner.models] == available
        assert runner._meta.client is metadata_client and not metadata_client.closed
        assert turn.client.rpc is turn_client and not turn_client.closed and not turn.task.done()
        assert runner.fake.clients[-1].closed
        runner.answer("a" * 16, CHAT, rid, "allow", None, None)
        await turn.task
    finally:
        await runner.close(final=True)


async def test_agent_dispatches_models_requests_and_shared_limit(runner, home, monkeypatch):
    from studio_agent import sessions, store
    from studio_agent.agent import Agent
    from studio_agent.pin import PinStore
    from studio_agent.turns import Runner
    from test_agent import opened, req

    monkeypatch.setattr(sessions, "chats", lambda *args: [{"chat": "claude-session"}])
    runner.models, runner.efforts = [{"id": "codex-test", "label": "Codex"}], ["ultra"]
    runner.catalog = {"version": "test", "models": runner.models, "efforts": runner.efforts}
    claude = Runner(lambda f: None, choices=store.Choices(home), cli_path=None)
    agent = Agent(store.Config(projects_root=str(home), max_turns=2), PinStore(home), claude, cc_version="test",
                  models=[{"id": "opus", "label": "Opus"}], efforts=["high"], codex=runner)
    await opened(agent)
    monkeypatch.setattr(codex_rpc, "version", lambda path: "test")
    assert agent.hello()["codex_models"] is True
    out = await agent.handle(req("models", engine="codex"))
    assert out[0]["ok"] and out[0]["data"]["codex"] == runner.catalog
    assert runner.fake.clients[-1].closed
    # Выборки усилий дальше задаёт этот тест, независимо от пробы каталога.
    runner.efforts = ["ultra"]
    runner.models[0]["efforts"] = runner.efforts
    runner.catalog["efforts"] = runner.efforts
    pid = projects.pid(runner.project.name)
    out = await agent.handle(req("chats", project=pid))
    assert [c.get("engine", "claude") for c in out[0]["data"]["items"]] == ["claude", "codex"]
    assert agent.hello()["codex"]["efforts"] == ["ultra"]
    out = await agent.handle(req("turn", project=pid, chat=CHAT, text="Тест", engine="codex", model="opus", effort=None))
    assert out[0]["code"] == "invalid" and not runner.live()
    # Общий предел — два хода обоих помощников; недействительная просьба не стартует третий процесс.
    monkeypatch.setattr(claude, "live", lambda: {"one": False, "two": False})
    out = await agent.handle(req("turn", project=pid, chat=CHAT, text="Тест", engine="codex", model="codex-test", effort="ultra"))
    assert out[0]["code"] == "busy" and not runner.live()
    monkeypatch.setattr(claude, "live", lambda: {})
    out = await agent.handle(req("turn", project=pid, chat=CHAT, text="Тест", engine="codex", model="codex-test", effort="ultra"))
    assert out[0]["ok"]
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    out = await agent.handle(req("answer", project=pid, chat=CHAT, engine="codex", request_id=rid, decision="allow"))
    assert out[0]["ok"]
    await task
    await runner.close(final=True)


CHILD = "01999999-2222-7333-8444-888888888888"
GRANDCHILD = "01999999-2222-7333-8444-aaaaaaaaaaaa"
FOREIGN = "01999999-2222-7333-8444-999999999999"


def approval(rid, thread, command):
    return {"id": rid, "method": "item/commandExecution/requestApproval",
            "params": {"threadId": thread, "turnId": "child-turn", "itemId": f"c{rid}", "command": command}}


async def test_subagent_requests_reach_the_owner_and_foreign_threads_stay_rejected(runner, monkeypatch):
    """Запрос потока, порождённого ходом (collabAgentToolCall, thread/started c parentThreadId, вложенный
    субагент), — карточка «Подзадача», ответ тем же id; посторонний поток — отказ без карточки. Ход ребёнка —
    только статусом в сводке субагентов, его шаги в ленту родителя не попадают."""
    original = FakeRpc.request

    async def request(self, method, params):
        if method != "turn/start":
            return await original(self, method, params)
        self.factory.calls.append((method, params))
        spawn = {"id": "spawn1", "type": "collabAgentToolCall", "tool": "spawnAgent", "status": "inProgress",
                 "senderThreadId": THREAD, "receiverThreadIds": [CHILD], "prompt": "Проверь git",
                 "agentsStates": {CHILD: {"status": "pendingInit"}}}
        nested = {"id": "spawn2", "type": "collabAgentToolCall", "tool": "spawnAgent", "status": "inProgress",
                  "senderThreadId": CHILD, "receiverThreadIds": [GRANDCHILD], "prompt": "Глубже"}
        for frame in (
                approval(90, CHILD, "раньше порождения"),
                {"method": "item/started", "params": {"threadId": THREAD, "turnId": "turn1", "item": spawn}},
                {"method": "thread/started", "params": {"thread": {"id": CHILD, "parentThreadId": THREAD,
                                                                   "agentNickname": "Ревизор"}}},
                {"method": "thread/started", "params": {"thread": {"id": FOREIGN, "parentThreadId": EPHEMERAL}}},
                {"method": "turn/started", "params": {"threadId": CHILD, "turn": {"id": "child-turn"}}},
                {"method": "item/started", "params": {"threadId": CHILD, "item": {
                    "id": "c92", "type": "commandExecution", "command": "git status", "cwd": str(self.cwd)}}},
                {"method": "item/started", "params": {"threadId": CHILD, "item": nested}},
                approval(93, FOREIGN, "rm -rf /"),
                approval(92, CHILD, "git status")):
            self.inbox.put_nowait(frame)
        return {"turn": {"id": "turn1"}}

    async def send(self, frame):
        self.factory.replies.append(frame)
        if frame.get("id") == 92:
            self.inbox.put_nowait(approval(94, GRANDCHILD, "git log"))
        elif frame.get("id") == 94:
            self.inbox.put_nowait({"method": "turn/completed", "params": {"threadId": CHILD, "turn": {
                "id": "child-turn", "status": "completed"}}})
            self.done()

    monkeypatch.setattr(FakeRpc, "request", request)
    monkeypatch.setattr(FakeRpc, "send", send)
    pid = projects.pid(runner.project.name)
    runner.start(runner.project, pid, CHAT, "Запусти субагента", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        card = runner._turns[CHAT].asks[rid].event
        assert (card["subtask"], card["tool"], card["input"]["command"]) == ("Ревизор", "Shell", "git status")
        assert [reply["id"] for reply in runner.fake.replies] == [90, 93]
        assert all(reply["error"]["code"] == -32601 for reply in runner.fake.replies)
        running, [snapshot] = await runner.watch(pid, CHAT)
        assert snapshot["e"]["asks"][0]["subtask"] == "Ревизор"
        assert [step["id"] for step in runner._turns[CHAT].feed.steps] == ["spawn1"]
        runner.answer(pid, CHAT, rid, "allow", None, None)
        for _ in range(100):
            if len([f for f in runner.sent if f["e"]["k"] == "ask"]) == 2:
                break
            await asyncio.sleep(0)
        rid = next(iter(runner._turns[CHAT].asks))
        assert runner._turns[CHAT].asks[rid].event["subtask"] == "Агент 01999999"
        runner.answer(pid, CHAT, rid, "deny", None, None)
        await task
    finally:
        if not task.done():
            await runner.stop(pid, CHAT)
            await task
    assert runner.fake.replies[2:] == [{"id": 92, "result": {"decision": "accept"}},
                                       {"id": 94, "result": {"decision": "decline"}}]
    agents = [f["e"]["agents"] for f in runner.sent if f["e"]["k"] == "progress"][-1]
    assert [(row["id"], row["title"], row["status"]) for row in agents] == [
        (CHILD, "Ревизор", "completed"), (GRANDCHILD, "Агент 01999999", "running")]
    assert runner.sent[-1]["e"]["status"] == "done"


@pytest.mark.skipif(os.name != "nt", reason="Расширенные пути Windows")
def test_extended_windows_cwd_must_refer_to_the_same_project(tmp_path):
    project = tmp_path / "demo"
    project.mkdir()
    cwd = "\\\\?\\" + str(project)
    assert codex.same_project(cwd, project)
    assert not codex.same_project(cwd, tmp_path)
    assert not codex.same_project("", Path.cwd())


async def test_chat_listing_keeps_older_project_threads_on_later_pages(runner, monkeypatch):
    other = {"id": CHAT, "cwd": str(runner.project.parent)}
    own = {"id": THREAD, "cwd": str(runner.project), "preview": "Внешняя сессия"}
    calls = []

    async def request(self, method, params):
        assert method == "thread/list"
        calls.append(params.get("cursor"))
        if "cursor" not in params:
            return {"data": [other], "nextCursor": "older"}
        return {"data": [own, own]}

    monkeypatch.setattr(FakeRpc, "request", request)
    try:
        rows = await runner.chats(runner.project)
        assert calls == [None, "older"]
        assert [(r["chat"], r["tag"]) for r in rows] == [(THREAD, None)]
    finally:
        await runner.close(final=True)


async def test_manual_refresh_reconciles_the_session_index_with_a_background_full_scan(runner, monkeypatch):
    """Обычное открытие — только готовый индекс (`useStateDbOnly`), без полного обхода. Ручное обновление
    отвечает тем же индексом сразу и сверяет его полным обходом отдельным процессом; сессия вне индекса
    появляется в следующих списках, общий metadata-процесс обход не держит."""
    original = FakeRpc.request
    old = "01999999-2222-7333-8444-bbbbbbbbbbbb"
    gate = asyncio.Event()
    started = asyncio.Event()

    async def request(self, method, params):
        if method != "thread/list":
            return await original(self, method, params)
        self.factory.calls.append((method, params))
        rows = [{"id": THREAD, "cwd": str(self.factory.project), "preview": "Новая", "updatedAt": 20}]
        if not params.get("useStateDbOnly"):
            started.set()
            await gate.wait()
            rows.append({"id": old, "cwd": str(self.factory.project), "preview": "Старая", "updatedAt": 10})
        return {"data": rows}

    monkeypatch.setattr(FakeRpc, "request", request)
    clock = [1000.0]
    runner.now = lambda: clock[0]
    assert [row["title"] for row in await runner.chats(runner.project)] == ["Новая"]
    assert [p.get("useStateDbOnly") for m, p in runner.fake.calls if m == "thread/list"] == [True]
    assert [row["title"] for row in await runner.chats(runner.project, refresh=True)] == ["Новая"]
    scan = next(iter(runner._scans.values()))
    await started.wait()
    assert [row["title"] for row in await runner.chats(runner.project)] == ["Новая"]
    gate.set()
    await scan
    assert [row["title"] for row in await runner.chats(runner.project)] == ["Новая", "Старая"]
    assert [p.get("useStateDbOnly") for m, p in runner.fake.calls if m == "thread/list"] == [True, True, None, True, True]
    meta, full = runner.fake.clients
    assert full.closed and not meta.closed and not runner._scans
    # Тот же `refresh` шлёт опрос вкладок раз в 20 с: следующий обход — только через SCAN_EVERY_SEC.
    clock[0] += codex.SCAN_EVERY_SEC - 1
    await runner.chats(runner.project, refresh=True)
    assert not runner._scans and len(runner.fake.clients) == 2
    clock[0] += 1
    await runner.chats(runner.project, refresh=True)
    await asyncio.gather(*runner._scans.values())
    assert len(runner.fake.clients) == 3 and runner.fake.clients[2].closed
    await runner.close(final=True)
    assert [row["title"] for row in await runner.chats(runner.project)] == ["Новая"]


async def test_subagent_cache_reuses_equivalent_project_paths(runner):
    runner.fake.exists = True
    runner.aliases.put(runner.project, CHAT, THREAD)
    equivalent = runner.project / ".." / runner.project.name
    try:
        await runner.subagents(runner.project, CHAT)
        await runner.subagents(equivalent, CHAT)
        assert len([call for call in runner.fake.calls if call[0] == "thread/read"]) == 1
    finally:
        await runner.close(final=True)


async def test_expected_not_found_keeps_the_shared_metadata_process(runner):
    """Новый чат без thread: `history` и `state` получают штатный not_found живого сервера — общий
    metadata-процесс остаётся до простоя или обрыва канала."""
    with pytest.raises(Refused, match="not_found"):
        await runner.history(runner.project, CHAT, None, 10)
    await runner.state(runner.project, CHAT)
    assert len(runner.fake.clients) == 1 and not runner.fake.clients[0].closed
    runner.fake.read_error = codex_rpc.RpcError(method="thread/read", code=-32603)
    with pytest.raises(codex_rpc.RpcError):
        await runner.history(runner.project, CHAT, None, 10)
    assert len(runner.fake.clients) == 1 and not runner.fake.clients[0].closed
    runner.fake.read_error = codex_rpc.RpcError(transport=True)
    with pytest.raises(codex_rpc.RpcError):
        await runner.history(runner.project, CHAT, None, 10)
    assert runner.fake.clients[0].closed and runner._meta.client is None


async def test_subagents_of_a_new_chat_are_empty_until_codex_creates_the_thread(runner):
    try:
        assert await runner.subagents(runner.project, CHAT) == {"items": []}
        runner.fake.exists = True
        runner.aliases.put(runner.project, CHAT, THREAD)
        assert await runner.subagents(runner.project, CHAT) == {"items": []}
        assert [method for method, _ in runner.fake.calls].count("thread/read") == 2
    finally:
        await runner.close(final=True)


async def test_oversized_history_is_refused_without_restarting_the_shared_process(runner):
    """`thread/read` длиннее `codex_rpc.LINE_MAX` — отказ `too_large` этому чтению; общий `_meta` живёт."""
    runner.fake.read_error = codex_rpc.RpcError(method="thread/read", too_large=True)
    for read in (runner.history(runner.project, CHAT, None, 10), runner.subagents(runner.project, CHAT),
                 runner.history_image(runner.project, CHAT, "m", 0), runner.fork_chat(runner.project, CHAT)):
        with pytest.raises(Refused) as refused:
            await read
        assert refused.value.code == "too_large"
    assert len(runner.fake.clients) == 1 and not runner.fake.clients[0].closed and runner._meta.client is not None
