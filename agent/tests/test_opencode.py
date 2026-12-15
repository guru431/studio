"""Контракт OpenCode ACP ↔ мост без CLI, сети и квоты владельца."""

import asyncio
from pathlib import Path

import pytest

from studio_agent import metadata, opencode, opencode_rpc, projects
from studio_agent.errors import Refused
from turn_events import asking

CHAT = "11111111-2222-4333-8444-555555555555"
SESSION = "ses_test123"


def configuration(model="gateway/glm", effort="default"):
    return {"configOptions": [
        {"id": "model", "currentValue": model, "options": [
            {"value": "gateway/glm", "name": "GLM"}, {"value": "gateway/gpt", "name": "GPT"}]},
        {"id": "effort", "currentValue": effort, "options": [
            {"value": value, "name": value} for value in
            (("default", "high") if model == "gateway/glm" else ("default", "low", "xhigh"))]}]}


class FakeRpc:
    def __init__(self, factory, path, cwd):
        self.factory, self.cwd = factory, cwd
        self.info = {"agentInfo": {"version": "2.2.4"}}
        self.inbox = asyncio.Queue()
        self.closed = False
        self.config = configuration()
        self.response = asyncio.get_running_loop().create_future()

    async def connect(self):
        pass

    async def disconnect(self):
        self.closed = True

    def update(self, update, target=SESSION):
        self.inbox.put_nowait({"method": "session/update", "params": {"sessionId": target, "update": update}})

    async def request(self, method, params, **kwargs):
        self.factory.calls.append((method, params))
        if method == "session/new":
            return {"sessionId": SESSION, **self.config}
        if method == "session/delete":
            self.factory.deleted.append(params["sessionId"])
            return {}
        if method == "session/set_config_option":
            self.config = configuration(params["value"] if params["configId"] == "model"
                                        else self.config["configOptions"][0]["currentValue"],
                                        params["value"] if params["configId"] == "effort" else "default")
            return self.config
        if method == "session/load":
            if self.factory.missing:
                raise opencode_rpc.RpcError(not_found=True)
            for update in self.factory.history:
                self.update(update, params["sessionId"])
            return self.config
        if method == "session/list":
            own = [] if self.factory.missing else [
                {"sessionId": SESSION, "cwd": str(self.factory.project), "title": "Внешняя сессия",
                 "updatedAt": self.factory.updated}]
            return {"sessions": [*own, {"sessionId": "ses_other", "cwd": str(self.factory.project / "other")}]}
        if method == "session/prompt":
            self.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Ответ"}})
            self.update({"sessionUpdate": "tool_call", "toolCallId": "step1", "title": "Shell",
                         "rawInput": {"command": "git status"}, "status": "in_progress"})
            self.inbox.put_nowait(self.factory.ask)
            self.factory.prompted.set()
            return await self.response
        raise AssertionError(method)

    async def send(self, frame):
        self.factory.replies.append(frame)
        if frame.get("method") == "session/cancel":
            self.response.set_result({"stopReason": "cancelled"})
        elif "result" in frame and not self.response.done():
            self.update({"sessionUpdate": "tool_call_update", "toolCallId": "step1", "status": "completed",
                         "content": [{"type": "content", "content": {"type": "text", "text": "чисто"}}]})
            self.update({"sessionUpdate": "usage_update", "used": 100, "size": 1000})
            self.response.set_result({"stopReason": "end_turn"})


class Factory:
    def __init__(self, project):
        self.project = project
        self.calls, self.replies, self.clients, self.deleted, self.history = [], [], [], [], []
        self.missing = False
        self.updated = "2026-01-01T12:00:00Z"
        self.prompted = asyncio.Event()
        self.ask = {"id": 91, "method": "session/request_permission", "params": {"sessionId": SESSION,
            "toolCall": {"title": "Shell", "rawInput": {"command": "git status"}}, "options": [
                {"optionId": "once", "kind": "allow_once"}, {"optionId": "always", "kind": "allow_always"},
                {"optionId": "reject", "kind": "reject_once"}]}}

    def __call__(self, path, cwd):
        rpc = FakeRpc(self, path, cwd)
        self.clients.append(rpc)
        return rpc


@pytest.fixture
def runner(home):
    project = home / "demo"
    project.mkdir()
    factory, sent = Factory(project), []
    runner = opencode.OpenCodeRunner(sent.append, home=home, find_cli=lambda: Path("opencode.exe"), factory=factory)
    runner.catalog = {"version": "test", "models": [], "efforts": []}
    runner.fake, runner.sent, runner.project, runner.pid = factory, sent, project, projects.pid(project.name)
    return runner


async def test_probe_models_and_all_efforts_without_prompt_deletes_only_temporary(runner):
    assert await runner.probe(runner.project)
    assert runner.models == [{"id": "gateway/glm", "label": "GLM"}, {"id": "gateway/gpt", "label": "GPT"}]
    assert runner.efforts == ["default", "high", "low", "xhigh"]
    assert runner.catalog["defaults"] == {"model": "gateway/glm", "effort": "default", "access": "default"}
    assert not any(method == "session/prompt" for method, _ in runner.fake.calls)
    assert runner.fake.deleted == [SESSION] and all(c.closed for c in runner.fake.clients)


async def test_agent_can_probe_opencode_before_it_has_a_catalog(runner, home):
    from studio_agent import store
    from studio_agent.agent import Agent
    from studio_agent.pin import PinStore
    from studio_agent.turns import Runner
    from test_agent import opened, req

    runner.catalog = None
    claude = Runner(lambda _: None, choices=store.Choices(home), cli_path=None)
    agent = Agent(store.Config(projects_root=str(runner.project)), PinStore(home), claude,
                  cc_version='', models=[], efforts=[], opencode=runner)
    await opened(agent)
    assert 'opencode' not in agent.hello()
    response, *_ = await agent.handle(req('models', engine='opencode', passive=True))
    assert response['ok'] and response['data']['opencode'] == agent.hello()['opencode']
    assert runner.fake.deleted == [SESSION]


async def test_history_images_load_from_the_same_owned_session_and_release_the_rpc(runner):
    from test_image_input import PNG

    runner.aliases.put(runner.project, CHAT, SESSION)
    runner.fake.history = [{"sessionUpdate": "user_message_chunk", "messageId": "u",
                            "content": {"type": "image", "mimeType": PNG["mime"], "data": PNG["data"]}}]
    page = await runner.history(runner.project, CHAT, None, 30)
    message = page["items"][0]
    assert message["images"] == [{"index": 0, "name": "Изображение 1"}]
    assert await runner.history_image(runner.project, CHAT, message["id"], 0) == PNG
    with pytest.raises(Refused, match="not_found"):
        await runner.history_image(runner.project, CHAT, "foreign", 0)
    # открытым остаётся только общий процесс каталога (ревизии сессий), процессы чтения закрыты
    assert all(client.closed for client in runner.fake.clients if client is not runner._catalog_rpc.client)


async def test_history_pages_reuse_one_replay_until_the_session_revision_changes(runner):
    """Страницы истории и поиск: один `opencode acp` и replay на ревизию сессии (`updatedAt`), не на каждую страницу."""
    runner.aliases.put(runner.project, CHAT, SESSION)
    runner.fake.history = [
        {"sessionUpdate": "user_message_chunk", "messageId": f"u{n}", "content": {"type": "text", "text": f"вопрос {n}"}}
        for n in range(5)]

    def loads():
        return sum(method == "session/load" for method, _ in runner.fake.calls)

    first = await runner.history(runner.project, CHAT, None, 2)
    second = await runner.history(runner.project, CHAT, first["start"], 2)
    assert [m["text"] for m in second["items"]] == ["вопрос 1", "вопрос 2"] and second["total"] == 5
    assert loads() == 1 and len(runner.fake.clients) == 2        # процесс каталога + один процесс чтения
    runner.fake.history.append({"sessionUpdate": "user_message_chunk", "messageId": "u5",
                                "content": {"type": "text", "text": "вопрос 5"}})
    runner.fake.updated = "2026-01-01T12:05:00Z"                  # сессия изменилась — снова replay
    assert (await runner.history(runner.project, CHAT, None, 2))["total"] == 6 and loads() == 2
    runner.fake.missing = True                                    # сессию удалили — кэш не отвечает за неё
    with pytest.raises(Refused, match="not_found"):
        await runner.history(runner.project, CHAT, None, 2)
    await runner.close()
    assert all(client.closed for client in runner.fake.clients)


async def test_external_sessions_map_to_uuid_keep_project_and_history(runner, home):
    rows = await runner.chats(runner.project)
    assert len(rows) == 1
    row = rows[0]
    assert row["engine"] == "opencode" and row["tag"] is None and row["modified"] == 1767268800
    assert opencode.limits.CHAT_ID.fullmatch(row["chat"])
    assert runner.aliases.target(runner.project, row["chat"]) == SESSION
    assert (await runner.chats(runner.project))[0]["chat"] == row["chat"]
    with pytest.raises(Refused) as error:
        runner.aliases.target(runner.project / "other", row["chat"])
    assert error.value.code == "not_found"
    runner.fake.history = [
        {"sessionUpdate": "user_message_chunk", "messageId": "u1", "content": {"type": "text", "text": "Скажи "}},
        {"sessionUpdate": "user_message_chunk", "messageId": "u1", "content": {"type": "image"}},
        {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Ответ"}},
        {"sessionUpdate": "tool_call", "toolCallId": "s1", "title": "Shell"},
        {"sessionUpdate": "tool_call_update", "toolCallId": "s1", "status": "completed",
         "content": [{"type": "content", "content": {"type": "text", "text": "итог"}}]}]
    page = await runner.history(runner.project, row["chat"], None, 1)
    assert page["total"] == 2 and page["start"] == 1
    assert page["items"][0]["text"] == "Ответ" and page["items"][0]["steps"][0]["text"] == "итог"
    assert "Скажи" not in (home / "opencode-chats.json").read_text("utf-8")
    runner.fake.missing = True
    with pytest.raises(Refused) as error:
        await runner.history(runner.project, row["chat"], None, 10)
    assert error.value.code == "not_found"


async def test_turn_mapping_resume_permissions_snapshot_and_usage(runner, home):
    now = 100.0
    runner.monotonic = lambda: now
    runner.start(runner.project, runner.pid, CHAT, "Привет", "gateway/gpt", "xhigh")
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    running, snapshots = await runner.watch(runner.pid, CHAT)
    assert running and snapshots[0]["e"]["text"] == "Ответ"
    assert snapshots[0]["e"]["asks"][0]["always"]
    with pytest.raises(Refused):
        runner.answer("other", CHAT, rid, "allow", None, None)
    now = 101.5
    runner.answer(runner.pid, CHAT, rid, "always", None, None)
    await task
    assert runner.fake.replies[0] == {"id": 91, "result": {"outcome": {"outcome": "selected", "optionId": "always"}}}
    assert runner.sent[-1]["e"] == {"k": "done", "status": "done", "turn_ms": 1500, "session_ms": 1500}
    assert not runner.live() and runner.fake.clients[0].closed
    assert runner.aliases.target(runner.project, CHAT) == SESSION
    assert runner.choices.details(CHAT)["context"] == {"used": 100, "limit": 1000, "percent": 10}
    assert "Привет" not in (home / "opencode-chats.json").read_text("utf-8")
    now = 200.0
    runner.start(runner.project, runner.pid, CHAT, "Дальше", None, None)
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    now = 200.25
    runner.answer(runner.pid, CHAT, rid, "deny", "не надо", None)
    await task
    assert runner.sent[-1]["e"] == {"k": "done", "status": "done", "turn_ms": 250, "session_ms": 1750}
    assert len([1 for m, _ in runner.fake.calls if m == "session/new"]) == 1
    assert any(m == "session/load" for m, _ in runner.fake.calls)
    assert runner.fake.replies[-1]["result"]["outcome"]["optionId"] == "reject"


async def test_auto_explicitly_selects_once_and_images_use_embedded_data(runner):
    runner.start(runner.project, runner.pid, CHAT, "", None, None, access="auto",
                 images=[{"mime": "image/png", "data": "cG5n"}])
    await runner._turns[CHAT].task
    assert not any(f["e"]["k"] == "ask" for f in runner.sent)
    assert runner.fake.replies[0]["result"]["outcome"] == {"outcome": "selected", "optionId": "once"}
    prompt = next(p for m, p in runner.fake.calls if m == "session/prompt")
    assert prompt["prompt"] == [{"type": "image", "mimeType": "image/png", "data": "cG5n"}]


async def test_project_mcp_is_sent_on_session_new_and_load(runner, home):
    from studio_agent import mcp
    config = {'mcpServers': {'tools': {'command': 'python', 'args': ['-m', 'example'], 'env': {'KEY': 'private'}}}}
    mcp.save(home, runner.project, 'opencode', config)
    for _ in range(2):
        runner.start(runner.project, runner.pid, CHAT, 'Hello', None, None, access='auto')
        await runner._turns[CHAT].task
    starts = [p for method, p in runner.fake.calls if method in ('session/new', 'session/load')]
    assert len(starts) == 2
    assert all(p['mcpServers'] == mcp.opencode(config, {}) for p in starts)


async def test_stop_rejects_cards_cancels_prompt_and_close_prevents_new_work(runner):
    runner.start(runner.project, runner.pid, CHAT, "привет", None, None)
    task = runner._turns[CHAT].task
    await asking(runner)
    await runner.stop(runner.pid, CHAT)
    await task
    assert runner.sent[-1]["e"]["status"] == "stopped"
    assert runner.fake.clients[0].closed and not runner.live()
    await runner.close(hold=True)
    with pytest.raises(Refused) as error:
        runner.start(runner.project, runner.pid, CHAT, "снова", None, None)
    assert error.value.code == "busy"


async def test_state_reads_original_but_configures_only_temporary(runner):
    runner.aliases.put(runner.project, CHAT, "ses_original")
    runner.fake.history = [{"sessionUpdate": "usage_update", "used": 25, "size": 100}]
    data = await runner.state(runner.project, CHAT, "gateway/gpt", "xhigh", "auto")
    assert data == {"settings": {"model": "gateway/gpt", "effort": "xhigh", "access": "auto",
                                 'commands': [], 'additional_directories': []},
                    "context": {"used": 25, "limit": 100, "percent": 25}}
    assert all(p["sessionId"] == SESSION for m, p in runner.fake.calls if m == "session/set_config_option")
    assert runner.fake.deleted == [SESSION]
    assert not any(m == "session/prompt" for m, _ in runner.fake.calls)
    with pytest.raises(Refused):
        await runner.state(runner.project, CHAT, "gateway/glm", "xhigh")
    assert all(c.closed for c in runner.fake.clients)


async def test_question_schema_options_map_labels_back_to_values(runner):
    runner.fake.ask = {"id": 92, "method": "elicitation/create", "params": {"sessionId": SESSION, "mode": "form",
        "message": "Выберите менеджер", "requestedSchema": {"type": "object", "properties": {
            "pm": {"type": "string", "title": "Менеджер пакетов", "oneOf": [{"const": "bun", "title": "Bun"}]},
            "pm_custom": {"type": "string"}}, "required": ["pm"]}}}
    runner.start(runner.project, runner.pid, CHAT, "вопрос", None, None)
    task = runner._turns[CHAT].task
    rid = await asking(runner)
    assert runner._turns[CHAT].asks[rid].event["questions"][0]["question"] == "Менеджер пакетов"
    runner.answer(runner.pid, CHAT, rid, "allow", None, {"Менеджер пакетов": "Bun"})
    await task
    assert runner.fake.replies[-1] == {"id": 92, "result": {"action": "accept", "content": {"pm": "bun"}}}


async def test_question_selection_ids_keep_commas_and_duplicate_labels(runner):
    runner.fake.ask = {"id": 92, "method": "elicitation/create", "params": {"sessionId": SESSION, "mode": "form",
        "requestedSchema": {"type": "object", "properties": {
            "city": {"type": "array", "items": {"oneOf": [
                {"const": "moscow", "title": "Moscow, Russia"},
                {"const": "first", "title": "Same"}, {"const": "second", "title": "Same"}]}},
            "single": {"type": "string", "oneOf": [
                {"const": "first", "title": "Same"}, {"const": "second", "title": "Same"}]},
            "single_custom": {"type": "string"}}}}}
    runner.start(runner.project, runner.pid, CHAT, "вопрос", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        questions = runner._turns[CHAT].asks[rid].event["questions"]
        multi, single = [q["options"] for q in questions]
        assert len({o["id"] for o in multi}) == 3
        with pytest.raises(Refused, match="invalid"):
            runner.answer(runner.pid, CHAT, rid, "allow", None, {"city": "Same", "single": "Same"})
        runner.answer(runner.pid, CHAT, rid, "allow", None,
                      {"city": [multi[0]["id"], multi[2]["id"]], "single": [single[0]["id"]]})
        await task
        assert runner.fake.replies[-1]["result"] == {"action": "accept", "content": {
            "city": ["moscow", "second"], "single": "first"}}
    finally:
        if not task.done():
            await runner.stop(runner.pid, CHAT)
            await task


async def test_question_custom_text_that_matches_option_id_stays_text(runner):
    runner.fake.ask = {"id": 92, "method": "elicitation/create", "params": {"sessionId": SESSION, "mode": "form",
        "requestedSchema": {"type": "object", "properties": {
            "pick": {"type": "string", "oneOf": [{"const": "real", "title": "Real"}]},
            "pick_custom": {"type": "string"}}}}}
    runner.start(runner.project, runner.pid, CHAT, "вопрос", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        identity = runner._turns[CHAT].asks[rid].event["questions"][0]["options"][0]["id"]
        runner.answer(runner.pid, CHAT, rid, "allow", None, {"pick": identity})
        await task
        assert runner.fake.replies[-1]["result"]["content"] == {"pick_custom": identity}
    finally:
        if not task.done():
            await runner.stop(runner.pid, CHAT)
            await task


async def test_boolean_question_rejects_unrecognized_values(runner):
    runner.fake.ask = {"id": 92, "method": "elicitation/create", "params": {"sessionId": SESSION, "mode": "form",
        "requestedSchema": {"type": "object", "properties": {"enabled": {"type": "boolean"}}}}}
    runner.start(runner.project, runner.pid, CHAT, "вопрос", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        for value in ("yes", "1", "true "):
            with pytest.raises(Refused, match="invalid"):
                runner.answer(runner.pid, CHAT, rid, "allow", None, {"enabled": value})
        runner.answer(runner.pid, CHAT, rid, "allow", None, {"enabled": "FALSE"})
        await task
        assert runner.fake.replies[-1]["result"] == {"action": "accept", "content": {"enabled": False}}
    finally:
        if not task.done():
            await runner.stop(runner.pid, CHAT)
            await task


async def test_question_property_ids_distinguish_identical_titles(runner):
    runner.fake.ask = {"id": 92, "method": "elicitation/create", "params": {"sessionId": SESSION, "mode": "form",
        "requestedSchema": {"type": "object", "properties": {
            key: {"type": "string", "title": "Выбор"} for key in ("first", "second")}}}}
    runner.start(runner.project, runner.pid, CHAT, "вопрос", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        runner.answer(runner.pid, CHAT, rid, "allow", None, {"first": "A", "second": "B"})
        await task
        assert runner.fake.replies[-1]["result"] == {"action": "accept", "content": {"first": "A", "second": "B"}}
    finally:
        if not task.done():
            await runner.stop(runner.pid, CHAT)
            await task


async def test_foreign_request_is_rejected_without_card(runner):
    runner.fake.ask["params"]["sessionId"] = "ses_foreign"
    runner.start(runner.project, runner.pid, CHAT, "привет", None, None)
    task = runner._turns[CHAT].task
    await runner.fake.prompted.wait()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert runner.fake.replies[0]["error"]["code"] == -32601
    assert not any(f["e"]["k"] == "ask" for f in runner.sent)
    await runner.stop(runner.pid, CHAT)
    await task


async def test_task_child_session_request_gets_a_subtask_card(runner, monkeypatch):
    """Дочерняя сессия инструмента `task` текущего хода (metadata.sessionId, parentSessionId — сессия хода):
    её разрешение — карточка «Подзадача», ответ тем же id; сессия с чужим родителем — отказ без карточки."""
    original = FakeRpc.request
    child = "ses_child1"

    async def request(self, method, params, **kwargs):
        if method == "session/prompt":
            self.update({"sessionUpdate": "tool_call", "toolCallId": "task1", "title": "Проверка git",
                         "rawInput": {"description": "Проверка git", "subagent_type": "general"},
                         "status": "in_progress"})
            self.update({"sessionUpdate": "tool_call_update", "toolCallId": "task1", "rawOutput": {
                "metadata": {"parentSessionId": SESSION, "sessionId": child}}})
            self.update({"sessionUpdate": "tool_call_update", "toolCallId": "task2", "title": "Чужое",
                         "rawOutput": {"metadata": {"parentSessionId": "ses_other", "sessionId": "ses_foreign"}}})
            self.inbox.put_nowait({"id": 95, "method": "session/request_permission", "params": {
                "sessionId": "ses_foreign", "toolCall": {"title": "Shell"}, "options": []}})
        return await original(self, method, params, **kwargs)

    monkeypatch.setattr(FakeRpc, "request", request)
    runner.fake.ask["params"]["sessionId"] = child
    runner.start(runner.project, runner.pid, CHAT, "Запусти подзадачу", None, None)
    task = runner._turns[CHAT].task
    try:
        rid = await asking(runner)
        card = runner._turns[CHAT].asks[rid].event
        assert (card["subtask"], card["tool"], card["input"]) == ("Проверка git", "Shell", {"command": "git status"})
        assert runner.fake.replies == [{"id": 95, "error": {"code": -32601, "message": "Unsupported request"}}]
        runner.answer(runner.pid, CHAT, rid, "allow", None, None)
        await task
    finally:
        if not task.done():
            await runner.stop(runner.pid, CHAT)
            await task
    assert runner.fake.replies[-1] == {"id": 91, "result": {"outcome": {"outcome": "selected", "optionId": "once"}}}
    assert len([f for f in runner.sent if f["e"]["k"] == "ask"]) == 1


async def test_unavailable_cli_reports_error_without_prompt(runner):
    runner.find_opencode = lambda: None
    assert not await runner.probe(runner.project)
    runner.start(runner.project, runner.pid, CHAT, "привет", None, None)
    await runner._turns[CHAT].task
    assert runner.sent[-1]["e"]["status"] == "error" and not runner.fake.calls


async def test_probe_cleanup_failure_does_not_break_other_backends(runner):
    async def unavailable_cleanup(*_):
        raise opencode_rpc.RpcError(method="session/delete", code=-32601)

    runner._delete = unavailable_cleanup
    previous = runner.catalog
    assert not await runner.probe(runner.project)
    assert runner.catalog == previous and all(c.closed for c in runner.fake.clients)


async def test_history_revision_renews_catalog_idle_timer_and_listing_waits_for_disconnect(runner, monkeypatch):
    rows = await runner.chats(runner.project)
    client, = runner.fake.clients
    first_timer = runner._catalog_rpc._idle
    closing, release = asyncio.Event(), asyncio.Event()

    async def disconnect():
        closing.set()
        await release.wait()
        client.closed = True

    monkeypatch.setattr(client, "disconnect", disconnect)
    with monkeypatch.context() as patch:
        patch.setattr(metadata, "RPC_IDLE_SEC", 0)
        assert (await runner._row(runner.project, SESSION))["updatedAt"] == runner.fake.updated
        await asyncio.wait_for(closing.wait(), 1)
    assert first_timer.cancelled()
    listing = asyncio.create_task(runner.chats(runner.project))
    await asyncio.sleep(0)
    assert not listing.done() and len(runner.fake.clients) == 1
    release.set()
    assert await listing == rows and client.closed
    assert len(runner.fake.clients) == 2 and not runner.fake.clients[1].closed
    await runner.close()
    assert runner.fake.clients[1].closed


async def test_catalog_rpc_survives_a_server_error_and_closes_on_transport_failure(runner, monkeypatch):
    original = FakeRpc.request
    failure = {"error": opencode_rpc.RpcError(method="session/list", code=-32000, not_found=True)}

    async def request(self, method, params, **kwargs):
        if method == "session/list" and failure["error"] is not None:
            raise failure["error"]
        return await original(self, method, params, **kwargs)

    monkeypatch.setattr(FakeRpc, "request", request)
    with pytest.raises(opencode_rpc.RpcError):
        await runner.chats(runner.project)
    assert len(runner.fake.clients) == 1 and not runner.fake.clients[0].closed
    failure["error"] = None
    assert [row["title"] for row in await runner.chats(runner.project)] == ["Внешняя сессия"]
    assert len(runner.fake.clients) == 1
    failure["error"] = opencode_rpc.RpcError(transport=True)
    with pytest.raises(opencode_rpc.RpcError):
        await runner.chats(runner.project)
    assert runner.fake.clients[0].closed and runner._catalog_rpc.client is None


async def test_shared_open_checks_native_scope_before_load(runner):
    from unittest.mock import AsyncMock
    rpc = type("RPC", (), {})()
    rpc.request = AsyncMock(return_value={"sessions": [
        {"sessionId": SESSION, "cwd": str(runner.project), "additionalDirectories": [str(runner.project.parent)]}
    ]})
    with pytest.raises(Refused) as exc:
        await runner._open(rpc, runner.project, SESSION, [], shared=True)
    assert exc.value.code == "closed" and rpc.request.await_count == 1
    assert rpc.request.await_args.args[0] == "session/list"


async def test_history_never_loads_project_mcp(runner, monkeypatch):
    monkeypatch.setattr(opencode.mcp, "load", lambda *_: pytest.fail("metadata read project MCP"))
    rpc = await runner._connect(runner.project)
    try:
        await runner._open(rpc, runner.project, SESSION)
        assert runner.fake.calls[-1][1]["mcpServers"] == []
    finally:
        await rpc.disconnect()
