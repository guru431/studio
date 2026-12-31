"""Границы сетевых операций и отмены в ядре интеграций Studio."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from studio_native import core, execute


def test_rpc_cancel_mid_body_closes_stream_and_rechecks_delete(monkeypatch):
    import mcp_client as mcp
    import upstream

    calls = []

    async def run():
        reading = asyncio.Event()

        async def chunks():
            reading.set()
            await asyncio.Event().wait()
            yield b""

        @asynccontextmanager
        async def stream(conn, method, url, *, keyless, headers, timeout, **kw):
            assert keyless and headers == {"x": "value"} and conn.id == 7
            calls.append(method)
            try:
                yield SimpleNamespace(status_code=200, headers={}, aiter_bytes=chunks)
            finally:
                calls.append("closed")

        session = mcp.Session({"id": 7, "user_id": 1, "url": "https://service.test", "secret_enc": b""}, uid=1)
        session.session = "active"
        monkeypatch.setattr(mcp, "require_destination", lambda url: calls.append("checked"))
        monkeypatch.setattr(mcp.Session, "headers", lambda self: {"x": "value"})
        monkeypatch.setattr(upstream, "stream", stream)
        task = asyncio.create_task(session.rpc("ping", on_call=lambda: calls.append("accepted")))
        await until_ready(task, reading)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await session.close()

    asyncio.run(run())
    assert calls == ["checked", "accepted", "POST", "closed", "checked", "DELETE", "closed"]


async def until_ready(task, event):
    waiter = asyncio.create_task(event.wait())
    try:
        await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            await task
            pytest.fail("Операция завершилась раньше ожидания")
    finally:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


def test_review_does_not_commit_after_access_loss(monkeypatch):
    import mcp_catalog_policy
    import mcp_client as mcp

    events = []

    class Session:
        def __init__(self, item, *, uid, disabled_ok):
            assert uid == 4 and disabled_ok

        async def tools(self):
            return []

        async def close(self):
            events.append("closed")

    def denied():
        events.append("denied")
        raise HTTPException(403)

    monkeypatch.setattr(mcp, "Session", Session)
    monkeypatch.setattr(mcp, "row", lambda uid, sid, own: {})
    monkeypatch.setattr(mcp_catalog_policy, "approve", lambda *args: pytest.fail("approval"))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(mcp.review_catalog(7, 4, "old", recheck=denied))
    assert refused.value.status_code == 403
    assert events == ["closed", "denied"]


def test_mcp_checks_permission_after_request_preparation(monkeypatch):
    import mcp_client as mcp
    import mcp_sections
    import upstream

    calls = []
    session = mcp.Session({"id": 7, "user_id": 1, "url": "https://service.test", "secret_enc": b""}, uid=1)
    monkeypatch.setattr(mcp, "require_destination", lambda url: calls.append("checked"))
    monkeypatch.setattr(mcp.Session, "headers", lambda self: calls.append("headers") or {})
    monkeypatch.setattr(upstream, "stream", lambda *a, **kw: pytest.fail("stale authorization"))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(mcp_sections.call(session, "example", {}, allow=lambda: not calls))
    assert refused.value.status_code == 409 and calls == ["checked", "headers"]


def test_partial_artifact_never_reaches_history_and_releases_provider(monkeypatch):
    import mcp_sections as mcp

    closed = []

    async def close():
        closed.append(True)

    async def relay(*args, **kwargs):
        return mcp.ArtifactStream(SimpleNamespace(aclose=close), iter(()), status_code=206)

    monkeypatch.setattr(mcp, "relay", relay)
    with pytest.raises(ValueError, match="incomplete artifact"):
        asyncio.run(mcp._save_artifact(SimpleNamespace(uid=4), "id", "text/plain", "answer.txt", 100))
    assert closed == [True]


def test_local_tools_recheck_after_result(monkeypatch):
    import aitools_api
    import auth
    import forms

    events = []

    async def body(request, limit):
        return b'{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"pdf_info","arguments":{}}}'

    async def call(*args):
        events.append("called")
        return {"pages": 1}

    def check(request):
        if events:
            raise HTTPException(423)
        events.append("checked")

    monkeypatch.setattr(forms, "read_body", body)
    monkeypatch.setattr(aitools_api, "call", call)
    monkeypatch.setattr(auth, "recheck", check)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(execute(core.file_rpc_handle(object(), "1", "", "https://service.test")))
    assert refused.value.status_code == 423 and events == ["checked", "called"]


def test_disk_export_closes_file_after_put_finishes_on_disconnect(monkeypatch, tmp_path):
    import yandex_disk as disk

    file = tmp_path / "asset"
    file.write_bytes(b"data")
    handles = []

    async def model(*args):
        return SimpleNamespace(path="asset", id="a" * 32)

    async def accept(*args):
        pass

    async def run():
        started = asyncio.Event()

        async def put(request, row, auth, parts, stream, size, **kwargs):
            handles.append(stream)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                assert not stream.closed and disk.UPLOADS == {4}
                handles.append("cancelled")

        monkeypatch.setattr(disk, "put_stream", put)
        request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=4)))
        response = await disk.export_file(request)
        progress = response.body_iterator
        assert disk.UPLOADS == set()
        assert "event: progress" in await anext(progress)
        await started.wait()
        await progress.aclose()
        assert disk.UPLOADS == set()

    monkeypatch.setattr(disk, "UPLOADS", set())
    monkeypatch.setattr(disk, "read_model", model)
    monkeypatch.setattr(disk, "selected_connection", lambda request: ({}, object()))
    monkeypatch.setattr(disk, "check_destination", accept)
    monkeypatch.setattr(disk.media_spool, "root", lambda: tmp_path)
    monkeypatch.setattr(disk.media_library, "asset", lambda *args: (file,))
    asyncio.run(run())
    assert handles[0].closed and handles[1:] == ["cancelled"]


def test_disk_bytes_recheck_each_chunk_and_release_stream(monkeypatch):
    import yandex_disk as disk

    seen = []

    async def chunks(size):
        for chunk in (b"first", b"second"):
            seen.append(chunk)
            yield chunk

    @asynccontextmanager
    async def stream(*args, **kwargs):
        assert kwargs["follow_redirects"] is False
        try:
            yield SimpleNamespace(status_code=200, aiter_bytes=chunks)
        finally:
            seen.append("closed")

    def check(*args):
        if len(seen) == 2:
            raise HTTPException(403)

    async def run():
        blocks = disk.disk_bytes(object(), {}, object(), ["data"])
        assert await anext(blocks) == b"first"
        with pytest.raises(HTTPException):
            await anext(blocks)

    monkeypatch.setattr(disk.state, "HTTP", SimpleNamespace(stream=stream))
    monkeypatch.setattr(disk, "check_connection", check)
    asyncio.run(run())
    assert seen == [b"first", b"second", "closed"]


def test_webdav_limits_response_and_hides_provider_details(monkeypatch):
    import yandex_disk as disk

    @asynccontextmanager
    async def stream(method, url, **kwargs):
        assert kwargs["headers"]["Accept-Encoding"] == "identity"
        if method == "PROPFIND":
            yield httpx.Response(207, content=b"oversize")
        else:
            raise httpx.ReadTimeout("private")

    monkeypatch.setattr(disk.state, "HTTP", SimpleNamespace(stream=stream))
    monkeypatch.setattr(disk, "XML_MAX", 3)
    for method, code in (("PROPFIND", 502), ("PUT", 504)):
        with pytest.raises(HTTPException) as error:
            asyncio.run(disk.dav(None, method, "/", xml=True))
        assert error.value.status_code == code and "private" not in str(error.value.detail)


def test_open_webui_pause_cancels_both_waiters(monkeypatch):
    import clock
    import owui_link

    async def run():
        sleeping = asyncio.Event()
        wake = asyncio.Event()
        done = []

        async def sleep(seconds):
            sleeping.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                done.append(True)

        monkeypatch.setattr(clock, "SLEEP", sleep)
        task = asyncio.create_task(owui_link.Link._pause(SimpleNamespace(wake=wake), 1))
        await until_ready(task, sleeping)
        wake.set()
        await task
        assert done == [True] and not wake.is_set()

    asyncio.run(run())


def test_open_webui_file_delete_rechecks_before_remote_call(monkeypatch):
    import auth
    import owui

    def denied(request):
        raise HTTPException(403)

    monkeypatch.setattr(auth, "recheck", denied)
    monkeypatch.setattr(owui, "_delete_remote_file", lambda *args, **kw: pytest.fail("remote delete"))
    with pytest.raises(HTTPException):
        asyncio.run(execute(core.owui_remove_draft(object(), 4, "file", object())))


def test_reference_does_not_retry_failure_after_first_response(monkeypatch):
    import reference_routes
    import state

    calls = []

    @asynccontextmanager
    async def stream(method, url, **options):
        assert options["follow_redirects"] is False
        calls.append("direct")
        try:
            yield object()
        finally:
            calls.append("closed")

    async def run():
        with pytest.raises(httpx.ConnectTimeout):
            async with reference_routes.stream("rates", "GET", "https://service.test"):
                raise httpx.ConnectTimeout("connection interrupted")

    monkeypatch.setenv("STUDIO_ROUTE_RATES", "fallback")
    monkeypatch.setattr(state, "HTTP", SimpleNamespace(stream=stream))
    monkeypatch.setattr(reference_routes, "proxy_url", lambda: pytest.fail("response replayed"))
    asyncio.run(run())
    assert calls == ["direct", "closed"]


def test_feed_and_page_handle_unavailable_source_without_leaking_address(monkeypatch):
    import web_page
    import work_news

    async def fail(url, *, feed=False):
        raise httpx.ReadError(url)

    monkeypatch.setattr(web_page, "_fetch", fail)
    assert asyncio.run(work_news.source("https://service.test/private", "example")) is None
    with pytest.raises(ValueError) as error:
        asyncio.run(web_page.read("https://service.test/private"))
    assert "private" not in str(error.value)


def test_refresh_of_work_notes_never_swallows_cancellation(monkeypatch):
    import work_news

    async def cancel():
        raise asyncio.CancelledError

    monkeypatch.setattr(work_news, "tick", cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(work_news.watch())


def test_vector_worker_does_not_remove_replacement_on_cancel(monkeypatch):
    import knowledge

    async def run():
        started = asyncio.Event()
        replacement = object()

        async def drain():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                assert not knowledge.WORKER
                knowledge.WORKER.append(replacement)

        monkeypatch.setattr(knowledge, "WORKER", [])
        monkeypatch.setattr(knowledge, "_drain", drain)
        knowledge.kick()
        task, = knowledge.WORKER
        await until_ready(task, started)
        knowledge.kick()
        assert knowledge.WORKER == [task]
        await knowledge.stop()
        assert task.cancelled() and knowledge.WORKER == [replacement]

    asyncio.run(run())


def test_rerank_reports_only_provider_error_type(monkeypatch):
    import connections
    import knowledge
    import upstream

    async def request(conn, method, url, *, json, timeout):
        assert json == {"model": "rank", "query": "example", "documents": ["text"]}
        assert url.endswith("/rerank") and timeout == knowledge.TURN_TIMEOUT_SEC
        raise httpx.ReadError("hidden provider details")

    monkeypatch.setattr(upstream, "request", request)
    monkeypatch.setattr(connections, "_api", lambda conn: "https://service.test")
    monkeypatch.setattr(knowledge, "_source_conn", lambda internal: ({"rerank_model": "rank"}, object()))
    # Синхронный отбор кандидатов остаётся отдельной операцией ядра.
    assert core.knowledge_rerank([], None, {}) is None
    with pytest.raises(knowledge.SourceError) as error:
        asyncio.run(knowledge.rerank("example", ["text"], internal=True))
    assert error.value.code == "ReadError"


def test_cleaner_consumer_disconnect_stops_answer_after_stream_closes(monkeypatch):
    import cleaner_client as cleaner
    import upstream

    calls = []

    async def call(conn, method, path, **options):
        calls.append((method, path))
        return {"item_id": "answer"}

    async def lines():
        yield "event: part"
        yield 'data: {"text": "first"}'
        pytest.fail("read ahead")

    @asynccontextmanager
    async def stream(conn, method, url, *, timeout):
        assert method == "GET" and url.endswith("/answers/answer/events")
        try:
            yield SimpleNamespace(is_success=True, aiter_lines=lines)
        finally:
            calls.append("closed")

    async def run():
        preview = SimpleNamespace(conn=SimpleNamespace(base_url="https://service.test"), remote_id="chat",
                                  route="remote", snapshot="current", receipt="receipt")
        events = cleaner.events(preview)
        assert await anext(events) == ("part", {"text": "first"})
        await events.aclose()

    monkeypatch.setattr(cleaner.connections, "snapshot", lambda conn: "current")
    monkeypatch.setattr(cleaner, "call", call)
    monkeypatch.setattr(upstream, "stream", stream)
    asyncio.run(run())
    assert calls == [("POST", "/chats/chat/requests/send"), "closed", ("POST", "/chats/chat/answers/answer/stop")]


def test_oidc_rejects_unregistered_client_before_reading_body(monkeypatch):
    import auth
    import cleaner_oidc

    monkeypatch.setattr(cleaner_oidc, "_settings", lambda: None)
    monkeypatch.setattr(auth, "small_body", lambda *args: pytest.fail("unexpected read"))
    request = SimpleNamespace(headers={})
    for route in (cleaner_oidc.token, cleaner_oidc.manual_userinfo, cleaner_oidc.workspace_token):
        response = asyncio.run(route(request))
        assert response.status_code == 404 and response.headers["cache-control"] == "no-store"


def test_deadline_mark_rechecks_access_and_releases_slot_before_write(monkeypatch):
    import async_file
    import auth
    import knowledge_records as records

    slots = asyncio.Semaphore(1)
    calls = []

    async def verify(*args):
        assert slots.locked()
        calls.append("read")
        return True

    def denied(request):
        assert not slots.locked()
        calls.append("recheck")
        raise HTTPException(423)

    monkeypatch.setattr(records, "SEARCH_SLOTS", slots)
    monkeypatch.setattr(records, "_DEADLINES", {})
    monkeypatch.setattr(records, "document", lambda uid, ident: {"kb_id": "base"})
    monkeypatch.setattr(records.db, "reader", lambda db: object())
    monkeypatch.setattr(records.operations, "check", lambda uid: None)
    monkeypatch.setattr(async_file, "file_io", verify)
    monkeypatch.setattr(auth, "recheck", denied)
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=4)))
    with pytest.raises(HTTPException) as error:
        asyncio.run(records.mark("doc", records.Mark(key="a" * 64, done=True), request))
    assert error.value.status_code == 423 and calls == ["read", "recheck"] and not records._DEADLINES


def test_disk_body_cancel_releases_temporary_file_and_slot(monkeypatch, tmp_path):
    import yandex_disk as disk

    opened = []

    async def cancel(request, stream):
        assert disk.UPLOADS == {4}
        opened.append(stream)
        raise asyncio.CancelledError

    monkeypatch.setattr(disk, "UPLOADS", set())
    monkeypatch.setattr(disk, "selected_connection", lambda request: ({}, object()))
    monkeypatch.setattr(disk, "stage", cancel)
    monkeypatch.setattr(disk.state, "CFG", SimpleNamespace(tmp_dir=tmp_path))
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=4)),
                              headers={"x-studio-filename": "document.pdf", "content-length": "128"})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(disk.upload(request))
    assert opened[0].closed and not disk.UPLOADS


def test_contract_rejects_external_service_before_reading_any_data(monkeypatch):
    import mcp_client as mcp
    import mcp_contracts
    import upstream

    session = SimpleNamespace(sid=7, url="https://service.test", headers=lambda **kwargs: {})
    monkeypatch.setattr(mcp.cleaner_route, "forced", lambda: True)
    monkeypatch.setattr(mcp.cleaner_route, "is_external_url", lambda url: True)
    monkeypatch.setattr(upstream, "stream", lambda *args, **kwargs: pytest.fail("unapproved transfer"))
    with pytest.raises(HTTPException) as unavailable:
        asyncio.run(mcp_contracts.call(session, "GET", "/status"))
    assert unavailable.value.detail["code"] == "cleaner_forced"


def test_resolver_returns_only_unique_ips_and_hides_dns_errors(monkeypatch):
    import upstream

    async def run():
        async def resolve(host, port, **kwargs):
            if host == "bad.example.test":
                raise OSError("private")
            return [(0, 0, 0, "", (ip, port)) for ip in ("192.0.2.1", "2001:db8::1", "192.0.2.1")]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
        assert await upstream._resolve("example.test", 443) == ["192.0.2.1", "2001:db8::1"]
        with pytest.raises(httpx.ConnectError) as denied:
            await upstream._resolve("bad.example.test", 443)
        assert "private" not in str(denied.value)

    asyncio.run(run())


def test_open_webui_rechecks_after_waiting_for_file_lock(monkeypatch):
    import auth
    import owui

    async def run():
        lock = asyncio.Lock()
        calls = []

        def recheck(request):
            calls.append("check")
            assert lock.locked()
            raise HTTPException(423)

        monkeypatch.setattr(owui, "_file_lock", lambda aid: lock)
        monkeypatch.setattr(owui, "_send_turn", lambda *args: pytest.fail("locked"))
        monkeypatch.setattr(auth, "recheck", recheck)
        with pytest.raises(HTTPException):
            await owui._send(SimpleNamespace(id=2), SimpleNamespace(files=["draft"]), None, None, object())
        assert calls == ["check"] and not lock.locked()

    asyncio.run(run())


def test_directory_rejects_empty_bind_and_distinguishes_outage(monkeypatch):
    import ldap_auth as ldap

    guid = "00112233-4455-6677-8899-aabbccddeeff"
    calls = []

    @contextmanager
    def service(config):
        calls.append("lookup")
        try:
            yield object()
        finally:
            calls.append("release")

    @contextmanager
    def bind(config, user, password):
        assert calls[-1] == "release" and user == "{" + guid + "}"
        calls.append("bind")
        if password == "denied":
            raise ldap.LDAPInvalidCredentialsResult()
        if password == "offline":
            raise OSError("private")
        yield object()

    found = set()
    monkeypatch.setattr(ldap, "_service", service)
    monkeypatch.setattr(ldap, "_search", lambda conn, cfg, selector, limit: found)
    monkeypatch.setattr(ldap, "_connection", bind)
    assert not ldap.verify(object(), guid, "") and not calls
    assert not ldap.verify(object(), guid, "missing")
    assert calls == ["lookup", "release"]
    found.add(guid)
    assert not ldap.verify(object(), guid, "denied")
    with pytest.raises(ldap.Unavailable):
        ldap.verify(object(), guid, "offline")
    assert ldap.verify(object(), guid, "accepted")
    assert calls.count("bind") == 3


def test_smtp_probe_closes_on_tls_failure_before_login(monkeypatch):
    import account_mail as mail

    seen = []

    class Transport:
        def __init__(self, host, port, *, timeout):
            assert (host, port, timeout) == ("smtp.example.test", 587, 10)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            seen.append("closed")

        def starttls(self, *, context):
            seen.append("tls")
            raise OSError("private")

        def login(self, *args):
            pytest.fail("login before TLS")

    config = dict(host="smtp.example.test", port=587, tls="starttls", username="test", sender="a@example.test")
    monkeypatch.setattr(mail, "settings", lambda: config)
    monkeypatch.setattr(mail.smtplib, "SMTP", Transport)
    monkeypatch.setattr(mail.ssl, "create_default_context", object)
    with pytest.raises(HTTPException) as unavailable:
        asyncio.run(mail.check())
    assert unavailable.value.status_code == 503
    assert unavailable.value.detail["code"] == "smtp" and "private" not in str(unavailable.value.detail)
    assert seen == ["tls", "closed"]


def test_mail_notices_log_only_known_failure_codes_and_release_task(monkeypatch, caplog):
    import account_mail
    import email_accounts
    import totp

    async def failed(email, subject, body):
        code = email if subject == totp.FAIL_MAIL[0] else "mail"
        raise HTTPException(503, {"code": code, "message": "private transport failure"})

    async def run():
        tasks = set()
        core.mail_authenticator_notice(17, None, tasks)
        assert not tasks
        core.mail_authenticator_notice(17, "owner@example.test", tasks)
        assert len(tasks) == 1
        await asyncio.gather(*tasks)
        assert not tasks
        await email_accounts.change_notice(17, "owner@example.test")

    monkeypatch.setattr(account_mail, "send", failed)
    asyncio.run(run())
    assert "fail notice for user 17 failed (unknown)" in caplog.text
    assert "change notice for user 17 failed (mail)" in caplog.text
    assert "owner@example.test" not in caplog.text and "private" not in caplog.text
