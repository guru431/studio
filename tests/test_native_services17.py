"""Контракты асинхронных переходов между ядром и сетевыми адаптерами."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, closing
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from studio_native import core, execute


def test_open_webui_closes_challenged_stream_before_probe_and_transfers_only_the_retry(monkeypatch):
    import owui
    import owui_tokens
    import upstream

    events = []
    account = SimpleNamespace(base_url="https://service.test")
    path = "/api/v1/files/test/content"

    async def access(acc):
        assert acc is account
        return "first"

    async def renew(acc, *, force, stale):
        assert acc is account and (force, stale) == (True, "first")
        events.append("renew")
        return "second"

    @asynccontextmanager
    async def stream(acc, method, url, *, auth, timeout):
        assert acc is account and (method, url, timeout) == ("GET", account.base_url + path, owui.TIMEOUT_SEC)
        events.append(("enter", auth))
        try:
            yield httpx.Response(401 if auth == "Bearer first" else 200)
        finally:
            events.append(("close", auth))

    async def probe(acc, method, url, *, auth, timeout):
        assert (acc, method, url, auth) == (account, "GET", account.base_url + owui.CHECK_PATH, "Bearer first")
        events.append("probe")
        return httpx.Response(401)

    monkeypatch.setattr(owui_tokens, "access", access)
    monkeypatch.setattr(owui_tokens, "renew", renew)
    monkeypatch.setattr(upstream, "request", probe)
    monkeypatch.setattr(upstream, "stream", stream)

    async def run():
        async with AsyncExitStack() as stack:
            assert (await owui._open(account, path, stack)).status_code == 200
            assert events == [("enter", "Bearer first"), ("close", "Bearer first"), "probe", "renew",
                              ("enter", "Bearer second")]

    asyncio.run(run())
    assert events[-1] == ("close", "Bearer second")


def test_completed_mcp_chat_stops_accepting_cancellation_before_job_result(monkeypatch):
    import mcp_sections

    identity = "job_" + "1" * 32
    session = SimpleNamespace(uid=2, sid=3)
    accepted = []
    methods = []
    job = core.McpJob.chat({"structuredContent": {"id": identity}}, lambda: accepted.append(True), 300)

    async def call(current, method, arguments):
        assert current is session and arguments == {"job_id": identity}
        methods.append(method)
        if method == "job_status":
            return {"structuredContent": {"status": "completed"}}
        assert job.cancel_catalog(session, None) is None
        assert job.cancel(session, [{"name": "job_cancel"}]) is None
        raise asyncio.CancelledError

    monkeypatch.setattr(mcp_sections, "call", call)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(mcp_sections._finish_job(session, job))
    assert accepted == [True] and methods == ["job_status", "job_result"]


def test_cleaner_rechecks_deadline_and_polls_only_valid_ids(monkeypatch):
    import cleaner_client as cleaner

    now = [100]
    requests = []

    async def context(*args):
        return "session"

    async def call(conn, method, path, **kwargs):
        requests.append((method, path))
        return {"status": "queued", "item_id": conn}

    async def sleep(seconds):
        assert seconds == 0.5
        now[0] += 180

    monkeypatch.setattr(cleaner.clock, "NOW", lambda: now[0])
    monkeypatch.setattr(cleaner.clock, "SLEEP", sleep)
    monkeypatch.setattr(cleaner, "context", context)
    monkeypatch.setattr(cleaner, "call", call)
    with pytest.raises(HTTPException) as bad:
        asyncio.run(cleaner.redact("../", "chat", "one", "text"))
    assert bad.value.status_code == 502 and requests == [("POST", "/chats/session/texts")]
    with pytest.raises(HTTPException) as waiting:
        asyncio.run(cleaner.redact("job", "chat", "one", "text"))
    assert waiting.value.status_code == 409
    assert requests[1:] == [("POST", "/chats/session/texts"), ("GET", "/chats/session/items/job")]


def test_index_worker_records_failures_but_leaves_cancelled_job_queued(monkeypatch):
    import knowledge

    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE kb_documents(id, user_id, deleted, kb_id, state, created);
            CREATE TABLE knowledge_bases(id, deleted);
            CREATE TABLE users(id, disabled);
            INSERT INTO users VALUES (1, 0), (2, 0);
            INSERT INTO kb_documents VALUES ('a', 1, NULL, NULL, 'queued', 0), ('b', 2, NULL, NULL, 'queued', 1);
        """)
        monkeypatch.setattr(knowledge.state, "DB", db)
        active = []

        async def vectors(doc):
            active.append((knowledge.ACTIVE_USER, doc))
            if doc == "a":
                raise RuntimeError
            raise asyncio.CancelledError

        monkeypatch.setattr(knowledge, "_vectors", vectors)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(execute(core.knowledge_drain()))
        assert active == [(1, "a"), (2, "b")] and knowledge.ACTIVE_USER is None
        assert dict(db.execute("SELECT id, state FROM kb_documents")) == {"a": "error", "b": "queued"}


def test_public_page_tries_second_checked_address_after_connect_failure(monkeypatch):
    import web_page

    seen = []

    async def resolve(host, port, *, public):
        assert (host, port, public) == ("public.example.test", 443, True)
        return ["93.184.216.34", "93.184.216.35"]

    def reply(request):
        assert request.headers["Host"] == request.extensions["sni_hostname"] == "public.example.test"
        seen.append(request.url.host)
        if len(seen) == 1:
            raise httpx.ConnectError("unavailable")
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, stream=httpx.ByteStream(b"text"))

    client = httpx.AsyncClient
    monkeypatch.setattr(web_page, "addresses", resolve)
    monkeypatch.setattr(web_page.httpx, "AsyncClient",
                        lambda **opts: client(transport=httpx.MockTransport(reply), **opts))
    assert asyncio.run(web_page.read("https://public.example.test/path")) == ("", "text")
    assert seen == ["93.184.216.34", "93.184.216.35"]


def test_mcp_event_reader_stops_on_matching_response_and_counts_unrelated_events():
    import mcp_client

    frames = [b'data: {"jsonrpc":"2.0","id":1,"result":{}}\n\n',
              b'data: {"jsonrpc":"2.0","id":2,"result":{"v":3}}\n', b"\n"]

    async def stream():
        for part in frames:
            yield part
        pytest.fail("reader continued past matching id")

    def receive(limit):
        reply = core.McpReply("text/event-stream", limit, 10, 2)
        operation = reply.read(SimpleNamespace(error=None), stream(), mcp_client.refused)
        return asyncio.run(execute(operation))

    size = sum(map(len, frames))
    assert receive(size) == {"v": 3}
    with pytest.raises(HTTPException) as rejection:
        receive(size - 1)
    assert "Ответ MCP больше" in rejection.value.detail["message"]


def test_mcp_invocation_rechecks_protection_after_discovery_before_any_rpc():
    import mcp_client

    row = {"protected_used": False}

    async def ensure():
        row["protected_used"] = True

    session = SimpleNamespace(ensure=ensure, sid=5, rpc=pytest.fail)
    tools = SimpleNamespace(calls={"invoke": (session, "tool", "source", {})},
                            _check_call=lambda *_: ({"protected": False}, row), reached=set(), protected=set())
    step = asyncio.run(execute(core.mcp_invoke(tools, "invoke", '{"url":"https://example.test/"}', False, None)))
    assert not tools.reached and not tools.protected
    assert step == {"kind": "mcp", "server": "source", "tool": "tool", "error": mcp_client.URL_REFUSED}


def test_webdav_walk_checks_quota_before_listing_the_next_directory():
    import yandex_disk

    seen = []

    async def listing(request, row, auth, path):
        seen.append(path)
        assert path == ("folder",)
        return {"items": [{"kind": "file", "name": "a", "size": 6},
                          {"kind": "folder", "name": "b", "size": None}]}

    operation = core.disk_archive_plan((None, None, None), (), [(("folder",), True)],
                                       (20, 10, 5, 120), listing, yandex_disk.fail)
    with pytest.raises(HTTPException) as rejection:
        asyncio.run(execute(operation))
    assert rejection.value.status_code == 413 and seen == [("folder",)]
