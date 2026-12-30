"""Контракты потока модели, повторной проверки доступа и отката вложений."""
import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import chat_core
import chat_exports
import chat_limits
import chat_project_files
import chat_shares
import clock
import connections
import email_accounts
import mcp_client
import mcp_sections
import mcp_sources
import media
import my_files
import project_links
import protected_policy
import python_tool
import security
import state
from studio_native import core, execute, stream
import takeout
import upstream


def test_cancel_gateway_round_exits_stream_before_finishing_thought(monkeypatch):
    trace = []
    task = SimpleNamespace(user_id=8, chat_id="chat", model="model", conn=SimpleNamespace(routed=False, id=1),
                           _card_free=lambda: trace.append("card"), _think_end=lambda: trace.append("thought"))
    monkeypatch.setattr(protected_policy, "dialog", lambda *_: False)
    monkeypatch.setattr(connections, "chat_recipient", lambda *_: "test")
    monkeypatch.setattr(connections, "chat_url", lambda *_: "https://gateway.example/test")

    async def scenario():
        started = asyncio.Event()

        async def lines():
            started.set()
            try:
                await asyncio.Future()
                yield "data: [DONE]"
            finally:
                trace.append("lines")

        @asynccontextmanager
        async def stream(*args, **kwargs):
            try:
                yield SimpleNamespace(status_code=200, aiter_lines=lines)
            finally:
                trace.append("response")

        monkeypatch.setattr(upstream, "stream", stream)
        operation = core.chat_gateway_round(task, {}, (False, False), (False, False))
        running = asyncio.create_task(execute(operation))
        await asyncio.sleep(0)
        if running.done():
            await running
        assert started.is_set()
        running.cancel("test")
        with pytest.raises(asyncio.CancelledError) as caught:
            await running
        assert caught.value.args == ("test",)

    asyncio.run(scenario())
    assert trace == ["card", "lines", "response", "thought"]


def test_mcp_checks_protection_again_after_photo_read(monkeypatch):
    trace = []
    task = SimpleNamespace(user_id=2, chat_id="chat", mcp_model_sid=3, photos={}, deadline=70)
    monkeypatch.setattr(clock, "NOW", lambda: 10)

    async def read(*args):
        trace.append("read")
        return []

    monkeypatch.setattr(chat_core, "fill_photos", read)
    monkeypatch.setattr(protected_policy, "dialog", lambda *_: trace == ["read"])
    monkeypatch.setattr(mcp_client, "row", lambda *args: args)
    monkeypatch.setattr(protected_policy, "mcp_model_trusted", lambda row: trace.append(row) or False)
    monkeypatch.setattr(mcp_sections, "ask_chat", lambda *_a, **_kw: pytest.fail("unexpected request"))
    operation = core.chat_mcp_round(task, {"messages": []}, (False, False))
    assert asyncio.run(execute(operation)) == (chat_limits.PROTECTED_OUT, None, [], "")
    assert trace == ["read", (2, 3)]


def test_cancel_reply_files_rolls_back_only_saved_objects(monkeypatch):
    trace = []

    async def scenario():
        blocked = asyncio.Event()

        async def save(uid, data, mime, name):
            if name == "one":
                return "saved"
            blocked.set()
            await asyncio.Future()

        async def remove(uid, mid):
            trace.append((uid, mid))

        monkeypatch.setattr(media, "save_async", save)
        monkeypatch.setattr(media, "delete_async", remove)
        files = [("one", "text/plain", b"a"), ("two", "text/plain", b"b")]
        operation = chat_project_files.store_attachments(8, "chat", "message", files, limit=2,
                                                         finalize=lambda: pytest.fail("unexpected commit"))
        saving = asyncio.create_task(operation)
        await asyncio.sleep(0)
        if saving.done():
            await saving
        assert blocked.is_set()
        saving.cancel("test")
        with pytest.raises(asyncio.CancelledError) as caught:
            await saving
        assert caught.value.args == ("test",)

    asyncio.run(scenario())
    assert trace == [(8, "saved")]


def test_archive_close_releases_file_and_own_slot_before_next_read(monkeypatch):
    mark = object()
    spool = BytesIO(b"data")
    monkeypatch.setattr(takeout, "RUNNING", {9: mark})
    monkeypatch.setattr(takeout, "CHUNK", 1)
    monkeypatch.setattr(clock, "NOW", lambda: 10)
    monkeypatch.setattr(media, "user_zone", lambda uid: None)
    monkeypatch.setattr(media, "ZipWriter", lambda zone: SimpleNamespace(entry=lambda *args: b"header"))

    async def remote(*args):
        return spool, 0, 4

    async def scenario():
        results = [("note.txt", 1, "stamp", "file", "text/plain")]
        body = stream(core.chat_archive_stream(9, "chat", b"chat.md", [], results, mark, lambda: True))
        assert await anext(body) == b"header"
        assert await anext(body) == b"chat.md"
        assert await anext(body) == b"header"
        assert spool.tell() == 0
        assert await anext(body) == b"d"
        assert spool.tell() == 1
        await body.aclose()
        assert spool.closed
        assert not takeout.RUNNING

    monkeypatch.setattr(chat_exports, "_result", remote)
    asyncio.run(scenario())


def test_prompt_sources_keep_requested_order_and_close_failed_session(monkeypatch):
    closed = []

    class Session:
        def __init__(self, item, *, uid):
            assert uid == 9
            self.sid = item["id"]

        async def close(self):
            closed.append(self.sid)

    async def catalog(session, timeout):
        if session.sid == 3:
            await asyncio.sleep(0)
        if session.sid == 2:
            raise TimeoutError
        return SimpleNamespace(prompts=[dict(title="", name="suggest", description="text", arguments=[])])

    def servers(uid, *, enabled_only):
        assert enabled_only
        return [dict(id=i, name=str(i)) for i in [1, 2, 3]]

    monkeypatch.setattr(mcp_client, "servers", servers)
    monkeypatch.setattr(mcp_client, "Session", Session)
    monkeypatch.setattr(mcp_sources, "catalog", catalog)
    found = asyncio.run(execute(core.chat_prompt_catalog(9, [3, 2, 8, 1])))
    assert [row["prompt"]["sid"] for row in found] == [3, 1]
    assert sorted(closed) == [1, 2, 3]


def test_cancel_isolated_tool_kills_drains_and_waits_for_child(monkeypatch):
    trace = []

    class Process:
        returncode = None

        def __init__(self):
            self.stdin = self.stdout = self
            self.remaining = iter([b"tail", b""])

        def write(self, payload):
            assert b"pass" in payload

        async def drain(self):
            trace.append("drain")

        def close(self):
            trace.append("close")

        async def read(self, n):
            if self.returncode is None:
                await asyncio.Future()
            trace.append("read")
            return next(self.remaining)

        def kill(self):
            trace.append("kill")
            self.returncode = -1

        async def wait(self):
            trace.append("wait")
            return self.returncode

    async def spawn(*args, **kwargs):
        assert args == ("fake",)
        assert set(kwargs["env"]) <= {"PATH", "HOME", "XDG_RUNTIME_DIR"}
        return Process()

    async def scenario():
        running = asyncio.create_task(python_tool.run([("main.py", b"pass")], {"confirmed": True}))
        await asyncio.sleep(0)
        running.cancel("test")
        with pytest.raises(asyncio.CancelledError) as caught:
            await running
        assert caught.value.args == ("test",)

    monkeypatch.setattr(python_tool, "command", lambda *args: ["fake"])
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    asyncio.run(scenario())
    assert trace == ["drain", "close", "kill", "read", "read", "wait"]


def test_shared_file_drops_a_block_protected_during_read(monkeypatch):
    trace = []
    body = SimpleNamespace(access="ticket", file="file")

    def select(sql, values):
        assert values == ("link", "file", 7)
        return SimpleNamespace(fetchone=lambda: {"download_name": "note.html"})

    def read(path, start, length):
        assert start == 0 and length == 2
        try:
            yield b"a"
            trace.append("protected")
            yield b"b"
        finally:
            trace.append("closed")

    async def scenario():
        response = await chat_shares.shared_file(body, object())
        assert response.media_type == "application/octet-stream"
        assert "sandbox" in response.headers["Content-Security-Policy"]
        assert response.headers["Content-Disposition"].startswith("attachment;")
        assert await anext(response.body_iterator) == b"a"
        with pytest.raises(HTTPException) as exc:
            await anext(response.body_iterator)
        assert exc.value.status_code == 404

    source = SimpleNamespace(stat=lambda: SimpleNamespace(st_size=2))
    monkeypatch.setattr(state, "DB", SimpleNamespace(execute=select), raising=False)
    monkeypatch.setattr(chat_shares, "_same_origin", lambda request: None)
    monkeypatch.setattr(chat_shares, "_visitor", lambda ticket: {"id": "link", "user_id": 7})
    monkeypatch.setattr(media, "_file", lambda row, thumb: source)
    monkeypatch.setattr(media, "_read", read)
    monkeypatch.setattr(protected_policy, "media_is_protected", lambda *args: "protected" in trace)
    asyncio.run(scenario())
    assert trace == ["protected", "closed"]


def test_partial_download_never_caches_an_unverified_snapshot(monkeypatch, tmp_path):
    opened = []

    async def capture(session, path, snapshot, *, expected_size):
        assert expected_size == 5
        opened.append(snapshot)
        snapshot.write(b"ab")
        raise asyncio.CancelledError("cancelled while receiving")

    async def scenario():
        with pytest.raises(asyncio.CancelledError):
            async with my_files._link_snapshot(object(), {"size": 5}, "file", "key", 60):
                pytest.fail("partial file became readable")
        assert opened[0].closed
        assert not my_files.LINK_SNAPSHOTS

    monkeypatch.setattr(state, "CFG", SimpleNamespace(tmp_dir=tmp_path), raising=False)
    monkeypatch.setattr(clock, "NOW", lambda: 10)
    monkeypatch.setattr(my_files, "LINK_SNAPSHOTS", {})
    monkeypatch.setattr(my_files, "_link_content", capture)
    asyncio.run(scenario())


def test_reused_snapshot_checks_live_access_again_before_yield(monkeypatch, tmp_path):
    checks = []
    row = {"id": "link", "size": 4, "content_digest": "sealed"}

    async def capture(session, path, snapshot, *, expected_size):
        assert not checks
        snapshot.write(b"abcd")
        return "digest", 4

    def live(lid, session):
        checks.append(lid)
        if len(checks) > 1:
            raise my_files._gone()

    async def scenario():
        async with my_files._link_snapshot(object(), row, "file", "key", 60) as first:
            assert not first.closed
        assert my_files.LINK_SNAPSHOTS["key"][0] is first
        with pytest.raises(HTTPException) as exc:
            async with my_files._link_snapshot(object(), row, "file", "key", 60):
                pytest.fail("reused snapshot escaped access check")
        assert exc.value.status_code == 404
        assert first.closed
        assert not my_files.LINK_SNAPSHOTS

    monkeypatch.setattr(state, "CFG", SimpleNamespace(tmp_dir=tmp_path), raising=False)
    monkeypatch.setattr(clock, "NOW", lambda: 10)
    monkeypatch.setattr(my_files, "LINK_SNAPSHOTS", {})
    monkeypatch.setattr(my_files, "_link_content", capture)
    monkeypatch.setattr(my_files, "_plain", lambda sealed: "digest")
    monkeypatch.setattr(my_files, "_require_live_link", live)
    asyncio.run(scenario())
    assert checks == ["link", "link"]


def test_cancel_pdf_signals_converter_and_waits_in_the_original_context(monkeypatch):
    trace = []

    async def worker(render, source, *, selection):
        assert selection and source == "html"
        cancel = chat_exports._CANCEL_PDF.get()
        assert not cancel.is_set()
        trace.append("started")
        while not cancel.is_set():
            await asyncio.sleep(0)
        trace.append("stopped")

    async def scenario():
        running = asyncio.create_task(chat_exports.render_pdf_async("html", selection=True))
        while not trace:
            if running.done():
                await running
            await asyncio.sleep(0)
        assert chat_exports._CANCEL_PDF.get() is None
        running.cancel("test")
        with pytest.raises(asyncio.CancelledError) as caught:
            await running
        assert caught.value.args == ("test",)
        assert trace == ["started", "stopped"]

    monkeypatch.setattr(asyncio, "to_thread", worker)
    asyncio.run(scenario())


def test_remote_text_preview_ignores_range_and_closes_response_on_overflow(monkeypatch):
    trace = []
    request = SimpleNamespace(headers={"range": "bytes=0-1"}, state=object())

    async def close():
        trace.append("closed")

    async def chunks():
        yield b"abc"
        yield b"d"
        pytest.fail("read past the preview limit")

    async def remote(session, route, headers, context, name, missing, *, inline):
        assert context.headers == {} and context.state is request.state
        assert route == "/files/content" and name == "report.txt"
        assert inline is None
        return mcp_sections.ArtifactStream(SimpleNamespace(aclose=close), chunks())

    monkeypatch.setattr(my_files, "PREVIEW_MAX", 3)
    monkeypatch.setattr(my_files, "_stream", remote)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(my_files.preview_file(object(), "folder/report.txt", request))
    assert exc.value.status_code == 413
    assert trace == ["closed"]


def test_project_password_success_cannot_revive_a_revoked_link(monkeypatch):
    trace = []
    body = SimpleNamespace(token="ticket", password="sample")

    def live(request, *, token):
        assert token == body.token
        trace.append("live")
        if "verified" in trace:
            raise my_files._gone()
        return {"id": "link", "password_hash": "encoded"}

    def verify(value, encoded):
        assert value == body.password and encoded == "encoded"
        trace.append("verified")
        return True

    monkeypatch.setattr(state, "DB", object(), raising=False)
    monkeypatch.setattr(project_links, "live", live)
    monkeypatch.setattr(project_links, "entries", lambda row: pytest.fail("stale listing"))
    monkeypatch.setattr(email_accounts, "throttle", lambda *args: trace.append("reserved"))
    monkeypatch.setattr(email_accounts, "refund", lambda *args: trace.append("refunded"))
    monkeypatch.setattr(security, "verify_password", verify)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(project_links.verified(body, object()))
    assert exc.value.status_code == 404
    assert trace == ["live", "reserved", "verified", "refunded", "live"]
