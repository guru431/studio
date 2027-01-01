"""Проверки на границах интеграций Studio и прикладных операций Rust."""
import asyncio
from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from studio_native import core


def test_owui_login_uses_distinct_credentials_for_each_request(monkeypatch):
    import owui
    import upstream

    account = SimpleNamespace(base_url="https://service.test")
    seen = []

    async def request(acc, method, url, **options):
        assert acc is account
        assert options.pop("timeout") == owui.TIMEOUT_SEC
        seen.append((method, url.removeprefix(account.base_url), options))
        return object()

    replies = SimpleNamespace(version=lambda *_: "version", signin=lambda *_: "user", session=lambda *_: "persistent")
    monkeypatch.setattr(owui, "_replies", replies)
    monkeypatch.setattr(upstream, "request", request)
    assert asyncio.run(owui._config(account)) == "version"
    assert asyncio.run(owui._signin(account, "user@example.test", "example")) == "user"
    assert asyncio.run(owui._session(account, "short")) == "persistent"
    assert seen == [
        ("GET", "/api/config", {"keyless": True}),
        ("POST", "/api/v1/auths/signin", {"keyless": True, "json": {"email": "user@example.test", "password": "example"}}),
        ("POST", "/api/v1/auths/sessions", {"auth": "Bearer short", "json": {"name": owui.SESSION_NAME}}),
    ]


def test_owui_transport_failure_hides_diagnostics_and_leaves_other_errors_alone(caplog):
    import owui

    async def fail(error):
        async with owui._errors(SimpleNamespace(id=12)):
            raise error

    with pytest.raises(HTTPException) as unavailable:
        asyncio.run(fail(httpx.ConnectTimeout("private destination")))
    assert unavailable.value.status_code == 503
    assert "private destination" not in str(unavailable.value.detail) + caplog.text
    error = ValueError("outside transport")
    with pytest.raises(ValueError) as other:
        asyncio.run(fail(error))
    assert other.value is error
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(fail(asyncio.CancelledError()))


def test_mcp_file_permission_revoked_before_reading_any_metadata(monkeypatch):
    import mcp_client
    import mcp_files

    def hidden(uid, sid):
        assert (uid, sid) == (3, 5)
        raise HTTPException(404)

    monkeypatch.setattr(mcp_client, "row", hidden)
    task = SimpleNamespace(user_id=3)
    assert not mcp_files._allowed(task, 5, "old", "upload", file=object())


def test_mcp_session_reuses_negotiated_version_and_closes_all_servers():
    import mcp_client

    events = []

    class Session(mcp_client.Session):
        async def initialize(self):
            events.append(("initialize", self.sid))
            self.version = mcp_client.PROTOCOL

        async def close(self):
            events.append(("close", self.sid))

    async def run():
        tools = mcp_client.Tools(2, "chat", [7, 8])
        for sid in tools.ids:
            row = dict(id=sid, user_id=2, url="https://service.test", secret_enc=b"")
            session = Session(row, uid=2)
            tools.sessions.append(session)
            await session.ensure()
            await session.ensure()
        await tools.close()

    asyncio.run(run())
    assert events == [("initialize", 7), ("initialize", 8), ("close", 7), ("close", 8)]


def test_record_reader_releases_connection_on_lookup_failure(monkeypatch):
    import knowledge_records

    events = []

    @contextmanager
    def reader():
        events.append("open")
        try:
            yield "reader"
        except ValueError:
            events.append("error")
            raise
        finally:
            events.append("close")

    def fail(conn, uid, bases, body, today):
        assert (conn, uid, bases, today) == ("reader", 7, ["id"], "2026-01-02")
        raise ValueError

    monkeypatch.setattr(knowledge_records, "_lookup", fail)
    with pytest.raises(ValueError):
        core.knowledge_read_records(reader, 7, ["id"], object(), "2026-01-02")
    assert events == ["open", "error", "close"]


def test_knowledge_stops_before_external_source_with_forced_cleaner(monkeypatch):
    import cleaner_route
    import knowledge

    monkeypatch.setattr(knowledge, "source", lambda: {"connection_id": 7})
    monkeypatch.setattr(knowledge, "_shared", lambda cid: SimpleNamespace(id=cid, proxied=True, routed=False))
    monkeypatch.setattr(cleaner_route, "forced", lambda: True)
    monkeypatch.setattr(cleaner_route, "is_external", lambda conn: conn.id == 7)
    assert knowledge.source_off()
    assert knowledge._source_conn(internal=False) is None
    assert knowledge._source_conn(internal=True) is None


def test_job_status_accepts_json_ticket_list_and_closes_session_on_timeout(monkeypatch):
    import mcp_sections

    calls = []

    class Session:
        async def initialize(self):
            calls.append("opened")

        async def close(self):
            calls.append("closed")

    async def call(session, method, args):
        calls.append((method, args))
        raise TimeoutError

    # section_ticket выдаёт срез JSON-массива с одним id.
    monkeypatch.setattr(mcp_sections, "redeem", lambda *args: (Session(), ["job-id"]))
    monkeypatch.setattr(mcp_sections, "call", call)
    with pytest.raises(TimeoutError):
        asyncio.run(mcp_sections.status("photo", mcp_sections.JobIn(ticket="valid"), object()))
    assert calls == ["opened", ("job_status", {"job_id": "job-id"}), "closed"]


def test_disk_upload_slot_releases_only_successful_entry(monkeypatch):
    import yandex_disk

    monkeypatch.setattr(yandex_disk, "UPLOADS", set())
    with pytest.raises(asyncio.CancelledError):
        with yandex_disk.upload_slot(4):
            with pytest.raises(HTTPException) as busy:
                with yandex_disk.upload_slot(4):
                    pytest.fail("duplicate upload")
            assert busy.value.status_code == 429
            with yandex_disk.upload_slot(7):
                assert yandex_disk.UPLOADS == {4, 7}
            assert yandex_disk.UPLOADS == {4}
            raise asyncio.CancelledError
    assert not yandex_disk.UPLOADS


def test_upstream_rejects_direct_cleaner_request_and_stream_before_token(monkeypatch):
    import cleaner_route
    import connections
    import upstream

    conn = SimpleNamespace(id=4, routed=True)
    url = "https://provider.test/v1/models"
    monkeypatch.setattr(cleaner_route, "settings", lambda: {"base_url": "https://cleaner.test"})
    monkeypatch.setattr(connections, "token", lambda *_: pytest.fail("denied address received credentials"))
    monkeypatch.setattr(upstream, "_client", lambda *_: pytest.fail("denied address reached transport"))

    async def run():
        with pytest.raises(upstream.UpstreamRefused) as refused:
            await upstream.request(conn, "GET", url)
        assert refused.value.reason == "cleaner"
        with pytest.raises(upstream.UpstreamRefused) as refused:
            async with upstream.stream(conn, "GET", url):
                pytest.fail("direct request")
        assert refused.value.reason == "cleaner"

    asyncio.run(run())


def test_web_tool_rejects_unknown_url_before_search_or_provider_key(monkeypatch):
    import web

    def blocked(*args):
        pytest.fail("unlisted address reached a provider")

    monkeypatch.setattr(web, "_cached", blocked)
    reply = asyncio.run(web.call("read_page", '{"url":"https://unknown.test"}', blocked, ["page"], {}))
    assert reply["error"] == web.NOT_KNOWN


def test_original_is_not_served_after_access_is_revoked(monkeypatch):
    import auth
    import knowledge_records
    import media

    events = []
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=12)))

    async def read(uid, doc_id):
        events.append((uid, doc_id))
        return {"name": "sample.pdf"}, b"example"

    def deny(current):
        assert current is request
        events.append("recheck")
        raise HTTPException(401)

    monkeypatch.setattr(knowledge_records, "read_original", read)
    monkeypatch.setattr(auth, "recheck", deny)
    monkeypatch.setattr(media, "disposition", lambda *_: pytest.fail("response after revocation"))
    with pytest.raises(HTTPException) as error:
        asyncio.run(knowledge_records.original("doc", request))
    assert error.value.status_code == 401
    assert events == [(12, "doc"), "recheck"]


def test_cancelled_open_webui_delete_waits_for_chat_lock(monkeypatch):
    import owui

    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=17)))

    async def run():
        waiting = asyncio.Event()
        lock = asyncio.Lock()

        def chat_lock(aid, chat):
            assert (aid, chat) == (3, "demo")
            waiting.set()
            return lock

        monkeypatch.setattr(owui, "load", lambda uid, aid: SimpleNamespace(id=aid))
        monkeypatch.setattr(owui, "chat_lock", chat_lock)
        monkeypatch.setattr(owui, "call", lambda *_: pytest.fail("delete before lock"))
        async with lock:
            action = asyncio.create_task(owui.delete_chat(3, "demo", request))
            await asyncio.wait_for(waiting.wait(), timeout=5)
            action.cancel()
            with pytest.raises(asyncio.CancelledError):
                await action
            assert lock.locked()
        assert not lock.locked()

    asyncio.run(run())
