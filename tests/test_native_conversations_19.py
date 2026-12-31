"""Допуск к выгрузке, выдача ссылок, отмена сетевых операций и работа с диалогом."""
import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import chat
import chat_context
import chat_core
import chat_exports
import chat_native_tools
import chat_pending
import chat_project_files
import chat_projects
import chat_records
import chat_shares
import chat_summary
import chat_tables
import clock
import email_accounts
import mcp_contracts
import mcp_sections
import memory
import my_files
import skills
import state
from conftest import make_user, signin
from studio_native import core, execute
import takeout
import upstream


def request(uid=12):
    return SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid), digest="test"))


def test_zip_cancellation_closes_server_before_returning(monkeypatch):
    trace = []

    @asynccontextmanager
    async def server(req, sid):
        trace.append((req.state.user.id, sid))
        try:
            yield "client", {}
        finally:
            trace.append("closed")

    async def post(client, method, url, *, content, content_type, reply_max, timeout):
        trace.append((client, method, url, json.loads(content)))
        assert timeout == my_files.ZIP_SEC
        assert content_type == "application/json" and reply_max == mcp_contracts.REPLY_MAX
        await asyncio.sleep(0)
        pytest.fail("request was not cancelled")

    async def scenario():
        body = my_files.ZipIn(path="docs", exclude=["x.txt"])
        task = asyncio.create_task(my_files.zip_files(8, body, request()))
        await asyncio.sleep(0)
        if task.done():
            await task
        task.cancel("disconnect")
        with pytest.raises(asyncio.CancelledError) as caught:
            await task
        assert caught.value.args == ("disconnect",)

    monkeypatch.setattr(my_files, "_server", server)
    monkeypatch.setattr(mcp_contracts, "call", post)
    asyncio.run(scenario())
    assert trace == [(12, 8), ("client", "POST", "/files/zip", {"path": "docs", "exclude": ["x.txt"]}), "closed"]


def test_link_content_cancellation_releases_both_slots(monkeypatch, tmp_path):
    trace = []

    async def chunks(size):
        trace.append(size)
        await asyncio.sleep(0)
        yield b"unreachable"

    @asynccontextmanager
    async def stream(target, method, url, **kwargs):
        assert target.id == 5 and kwargs["headers"]["Accept-Encoding"] == "identity"
        try:
            yield SimpleNamespace(status_code=200, headers={}, aiter_bytes=chunks)
        finally:
            trace.append("closed")

    async def receive():
        session = SimpleNamespace(sid=5, headers=lambda **kwargs: {})
        async with my_files._link_slot("link", "address"):
            await my_files._link_content(session, "file")

    async def scenario():
        task = asyncio.create_task(receive())
        await asyncio.sleep(0)
        if task.done():
            await task
        assert my_files.LINK_OPEN_IDS == {"link"} and my_files.LINK_OPEN_IPS == {"address"}
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not my_files.LINK_OPEN_IDS and not my_files.LINK_OPEN_IPS

    monkeypatch.setattr(my_files, "LINK_OPEN_IDS", set())
    monkeypatch.setattr(my_files, "LINK_OPEN_IPS", set())
    monkeypatch.setattr(mcp_sections, "endpoint", lambda session, path: "https://files.example" + path)
    monkeypatch.setattr(upstream, "stream", stream)
    monkeypatch.setattr(state, "CFG", SimpleNamespace(tmp_dir=tmp_path), raising=False)
    asyncio.run(scenario())
    assert trace == [my_files.LINK_HASH_CHUNK, "closed"]


def test_export_reserves_only_after_storage_returns(monkeypatch):
    occupied = object()

    async def stat(fn):
        assert not takeout.RUNNING
        takeout.RUNNING[12] = occupied

    monkeypatch.setattr(clock, "NOW", lambda: 25)
    monkeypatch.setattr(takeout, "EXPORTS", {"token": (12, ("photo",), 10)})
    monkeypatch.setattr(takeout, "RUNNING", {})
    monkeypatch.setattr(takeout, "_media_rows", lambda *_: [{}])
    monkeypatch.setattr(state, "CFG", SimpleNamespace(media_dir=SimpleNamespace(stat=object())), raising=False)
    monkeypatch.setattr(asyncio, "to_thread", stat)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(takeout.get_export("token", request()))
    assert exc.value.status_code == 409 and exc.value.detail == takeout.BUSY
    assert takeout.RUNNING == {12: occupied}


def test_cancel_storage_check_never_mints_an_export_token(monkeypatch):
    async def cancelled(fn):
        raise asyncio.CancelledError

    monkeypatch.setattr(clock, "NOW", lambda: 25)
    monkeypatch.setattr(takeout, "EXPORTS", {})
    monkeypatch.setattr(takeout, "_media_rows", lambda *_: [{}])
    monkeypatch.setattr(state, "CFG", SimpleNamespace(media_dir=SimpleNamespace(stat=object())), raising=False)
    monkeypatch.setattr(asyncio, "to_thread", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(takeout.create_export(takeout.ExportIn(sections=["photo"]), request()))
    assert not takeout.EXPORTS


def test_anonymous_limit_stops_chunked_read_before_parser(monkeypatch):
    async def chunks():
        yield b"ab"
        yield b"c"
        pytest.fail("read past the limit")

    monkeypatch.setattr(chat_shares, "PUBLIC_BODY_MAX", 2)
    req = SimpleNamespace(method="POST", url=SimpleNamespace(path="/share/unlock"), stream=chunks)
    result = asyncio.run(chat_shares.public_guard(req, lambda _: pytest.fail("called parser")))
    assert result.status_code == 413 and result.headers["cache-control"] == "no-store"
    assert not hasattr(req, "_body")


def test_declared_mcp_window_wins_and_cleaner_suppresses_tool_discovery(monkeypatch):
    trace = []
    conn = SimpleNamespace(cleaner=True, proxied=True)
    row = dict(id="chat", mcp_model_sid=7, model="model", connection_id=2, role_id=None, project_id="p")
    body = chat_core.EstimateIn(text="draft")

    async def window(selected, model):
        assert selected is conn
        trace.append(model)
        return 800

    async def mcp_window(user, server, model):
        trace.append((user, server, model))
        return 900

    def estimate(system, limits, blocks, prompt, enabled):
        assert not enabled and limits[2] == 0
        assert prompt[0] == "draft" and not prompt[1]
        return 27

    monkeypatch.setattr(chat_records, "_chat_connection", lambda *_: conn)
    monkeypatch.setattr(chat_context, "model_window", window)
    monkeypatch.setattr(mcp_sections, "chat_model_window", mcp_window)
    monkeypatch.setattr(chat_context, "_turn_specs", lambda *_: pytest.fail("unexpected discovery"))
    monkeypatch.setattr(chat_core, "ratio", lambda *_: 3.0)
    monkeypatch.setattr(chat_core, "_role", lambda *_: None)
    monkeypatch.setattr(chat_core, "_max_images", lambda *_: 2)
    monkeypatch.setattr(chat_core, "_turn_history", lambda *_: SimpleNamespace(estimate=estimate))
    monkeypatch.setattr(chat_summary.chat_system, "base", lambda *_: "")
    monkeypatch.setattr(chat_summary.chat_skills, "preview", lambda user, text, skill: text)
    assert asyncio.run(execute(core.chat_estimate(12, row, body))) == {"limit": 900, "tokens": 27}
    assert trace == ["model", (12, 7, "model")]


def test_stop_waiting_only_cancels_the_waiting_answer(monkeypatch):
    waiting = SimpleNamespace(chat_id="chat", card_wait=(1, 2), gave_up=False)
    active = SimpleNamespace(chat_id="chat", card_wait=None)
    other = SimpleNamespace(chat_id="other", card_wait=(1, 2), gave_up=False)
    cancelled = []

    async def cancel(streams):
        assert waiting.gave_up
        cancelled.extend(streams)

    monkeypatch.setattr(chat, "_chat_row", lambda *_: {})
    monkeypatch.setattr(chat, "STREAMS", {"a": waiting, "b": active, "c": other})
    monkeypatch.setattr(chat, "_cancel", cancel)
    result = asyncio.run(chat.stop_waiting("chat", request()))
    assert result.status_code == 204 and cancelled == [waiting] and not other.gave_up


def test_reminders_skip_failed_pass_and_propagate_cancellation(monkeypatch, caplog):
    ticks = []

    async def sleep(seconds):
        ticks.append(seconds)
        if ticks.count(seconds) >= 3:
            raise asyncio.CancelledError
        await asyncio.sleep(0)

    def remind():
        if len(ticks) == 1:
            raise RuntimeError("private message")
        ticks.append("reminded")

    monkeypatch.setattr(clock, "SLEEP", sleep)
    monkeypatch.setattr(chat_pending, "remind", remind)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(chat_pending._reminders())
    assert ticks == [60, 60, "reminded", 60]
    assert "RuntimeError" in caplog.text and "private message" not in caplog.text


def test_project_preview_requires_owner_before_recipient_lookup(monkeypatch):
    calls = []

    def reject(req, pid):
        calls.append((req.state.user.id, pid))
        raise chat_projects._gone()

    monkeypatch.setattr(chat_projects, "_member_owner", reject)
    monkeypatch.setattr(email_accounts, "limit_recipients", lambda *_: pytest.fail("unexpected lookup"))
    body = chat_projects.MemberPreview(login="reader", role="viewer")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(chat_projects.member_preview("p", body, request()))
    assert exc.value.status_code == 404 and calls == [(12, "p")]


def test_new_skill_over_quota_rolls_back_first_installation(studio, monkeypatch):
    uid = make_user(studio, "quota")
    monkeypatch.setattr(skills, "MAX_SKILLS", 1)
    body = skills.SkillIn(name="Title", text="Body", scope="chat")
    with pytest.raises(HTTPException) as exc:
        skills.create(uid, body)
    assert exc.value.status_code == 422
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id=?", (uid,)).fetchone()[0] is None
    assert not state.DB.execute("SELECT 1 FROM skills WHERE user_id=?", (uid,)).fetchone()


def test_archive_reads_project_memory_only_when_consumed(studio, monkeypatch):
    uid = make_user(studio, "export-owner")
    signin(studio, "export-owner")
    ids = {studio.c.post("/api/chat-projects", json={"name": name}).json()["id"] for name in ("One", "Two")}
    reads = []
    monkeypatch.setattr(memory, "list_for", lambda user, pid: reads.append((user, pid)) or [])
    projects = iter(takeout._chat_projects(uid, {}))
    assert not reads
    assert next(projects)["id"] == chat_projects.inbox(uid) and not reads
    first = next(projects)["id"]
    assert first in ids and reads == [(uid, first)]
    second = next(projects)["id"]
    assert ids == {first, second} and reads == [(uid, first), (uid, second)]
    assert next(projects, None) is None


def test_table_duplicate_diagnostic_keeps_source_line_and_decimal_text():
    assert chat_tables._json('{"amount":1.230}', "Rows") == {"amount": "1.230"}
    with pytest.raises(chat_tables.DuplicateField) as exc:
        chat_tables._json('{"amount":1,"amount":2}', "Rows", 7)
    assert str(exc.value) == "Rows, строка 7: повторяется поле 'amount'."


def test_private_project_tool_skips_lookup_on_protected_turn(monkeypatch):
    monkeypatch.setattr(chat_native_tools.chat_documents, "_request_text",
                        lambda _: pytest.fail("unexpected inspection of protected history"))
    task = SimpleNamespace(protected=True)
    result = asyncio.run(chat_native_tools.call(task, "list_files", {}))
    assert result["kind"] == "document" and "error" in result


def test_stopping_indexer_releases_only_the_cancelled_job(monkeypatch):
    other = object()

    async def current():
        try:
            await asyncio.sleep(0)
        finally:
            chat_project_files.INDEXER = other

    async def scenario():
        task = asyncio.create_task(current())
        monkeypatch.setattr(chat_project_files, "INDEXER", task)
        await asyncio.sleep(0)
        await chat_project_files.stop_indexer()
        assert task.cancelled() and chat_project_files.INDEXER is other

    asyncio.run(scenario())


def test_pdf_slot_cancel_and_process_disappearance_preserve_timeout(monkeypatch):
    running = set()
    monkeypatch.setattr(chat_exports, "RUNNING", running)

    async def scenario():
        with pytest.raises(asyncio.CancelledError):
            async with chat_exports.pdf_slot(12):
                assert running == {12}
                raise asyncio.CancelledError
        assert not running

    def kill():
        raise ProcessLookupError

    asyncio.run(scenario())
    monkeypatch.setattr(chat_exports, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(chat_exports, "time", SimpleNamespace(monotonic=lambda: 20))
    proc = SimpleNamespace(poll=lambda: None, kill=kill)
    with pytest.raises(subprocess.TimeoutExpired) as exc:
        core.chat_pdf_finished(proc, ["tool"], 5, SimpleNamespace(is_set=lambda: True))
    assert exc.value.timeout == 5 and exc.value.cmd == ["tool"]


def test_stream_disconnect_drains_iterator_before_reraising_cancel():
    trace = []

    async def send(scope, receive, write):
        assert (scope, receive, write) == ("scope", "receive", "write")
        raise asyncio.CancelledError("client")

    async def close():
        await asyncio.sleep(0)
        trace.append("closed")

    response = SimpleNamespace(st=SimpleNamespace(disconnect=lambda: trace.append("disconnected")),
                               body_iterator=SimpleNamespace(aclose=close))
    operation = core.chat_event_response(response, send, ("scope", "receive", "write"))
    with pytest.raises(asyncio.CancelledError) as exc:
        asyncio.run(execute(operation))
    assert exc.value.args == ("client",) and trace == ["disconnected", "closed"]


def test_document_language_applies_only_to_complete_source():
    source = {"name": "План.ФАЙЛ.PY", "text": "x = 1"}
    assert "```python" in chat_core._document(source, None)
    assert "```python" not in chat_core._document(source, "x =")
    assert "```python" not in chat_core._document(dict(source, name=".py"), None)
