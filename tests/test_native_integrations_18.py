"""Потоки интеграций, отмена сетевых запросов и повторная проверка доступа."""
import asyncio
from contextlib import AsyncExitStack, closing
from datetime import timezone
import sqlite3
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from studio_native import core, execute, stream


def test_mcp_checks_consent_after_last_chunk_before_completion(monkeypatch):
    import mcp_contracts
    import mcp_sections

    artifact = "art_" + "1" * 32
    methods = []

    async def rpc(session, name, args, **options):
        methods.append(name)
        if name == "artifact_upload":
            raise HTTPException(413)
        assert args == {"size": 3, "mime_type": "audio/wav", "storage": "local"}
        return {"structuredContent": {"id": artifact, "chunk_size": 1 << 20}}

    async def patch(session, method, path, **options):
        methods.append(method)
        assert method == "PATCH" and options["content"] == b"abc"
        return 200, {"id": artifact, "received": 3}

    monkeypatch.setattr(mcp_sections, "call", rpc)
    monkeypatch.setattr(mcp_contracts, "call", patch)
    with pytest.raises(HTTPException) as refusal:
        asyncio.run(mcp_sections.upload_artifact(
            object(), b"abc", "audio/wav", transfer={"name": "artifact_prepare_upload"},
            allow_transfer=lambda: "PATCH" not in methods))
    assert refusal.value.status_code == 409
    assert methods == ["artifact_upload", "artifact_prepare_upload", "PATCH"]


def test_catalogue_cancellation_closes_every_open_source(monkeypatch):
    import mcp_client
    import mcp_sources

    closed = []
    opened = []

    class Session:
        def __init__(self, item, *, uid):
            self.sid = item["id"]

        async def close(self):
            closed.append(self.sid)

    async def check():
        ready = asyncio.Event()

        async def catalog(session, timeout, *, refresh):
            opened.append(session.sid)
            if len(opened) == 2:
                ready.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(mcp_sources, "catalog", catalog)
        servers = [{"id": n, "name": "demo", "user_id": 1, "enabled": n != 3} for n in (1, 2, 3)]
        task = asyncio.create_task(execute(core.mcp_catalog_cards(1, servers, False)))
        wait = asyncio.create_task(ready.wait())
        await asyncio.wait({task, wait}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            await task
            pytest.fail("Запрос завершился до освобождения источников")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(mcp_client, "Session", Session)
    asyncio.run(check())
    assert sorted(closed) == sorted(opened) == [1, 2]


def test_mcp_relay_only_requests_blocks_on_demand_and_hides_provider_errors():
    reads = []

    async def blocks():
        for data in (b"one", b"four"):
            reads.append(data)
            yield data
        raise httpx.ReadError("hidden")

    async def run():
        relay = stream(core.mcp_file_bytes(blocks(), 3))
        assert await anext(relay) == b"one" and reads == [b"one"]
        with pytest.raises(ConnectionError, match="transfer limit"):
            await anext(relay)
        relay = stream(core.mcp_file_bytes(blocks(), 7))
        assert await anext(relay) == b"one" and await anext(relay) == b"four"
        with pytest.raises(ConnectionError, match="interrupted") as error:
            await anext(relay)
        assert "hidden" not in str(error.value)

    asyncio.run(run())


def test_cleaner_interrupted_stream_keeps_stop_path_until_done():
    import cleaner_client

    conn = SimpleNamespace(base_url="https://service.test")

    async def lines():
        yield "event: part"
        yield 'data: {"text": "first"}'
        yield "event: done"
        yield 'data: {"text": "last"}'

    async def run():
        reply = SimpleNamespace(is_success=True, aiter_lines=lines)
        feed = core.CleanerEvents(conn, "chat", {"item_id": "id"})
        events = stream(core.cleaner_read_events(feed, reply, cleaner_client.refused))
        assert await anext(events) == ("part", {"text": "first"})
        await events.aclose()
        assert feed.stop_path == "/chats/chat/answers/id/stop"
        feed = core.CleanerEvents(conn, "chat", {"item_id": "id"})
        events = stream(core.cleaner_read_events(feed, reply, cleaner_client.refused))
        assert [kind async for kind, _ in events] == ["part", "done"]
        assert feed.done and feed.stop_path is None

    asyncio.run(run())


def test_open_webui_cancelled_link_releases_waiters_and_keeps_replacement(monkeypatch):
    import owui_link

    events = []
    replacement = object()
    monkeypatch.setattr(owui_link, "LINKS", {7: replacement})

    async def connect():
        raise asyncio.CancelledError

    async def close():
        events.append("closed")

    async def run():
        waiter = asyncio.Event()
        link = SimpleNamespace(acc=SimpleNamespace(id=7), wake=asyncio.Event(), settled=waiter, sid="live",
                               _open=connect, _close_transport=close)
        with pytest.raises(asyncio.CancelledError):
            await execute(core.owui_run_link(link))
        assert link.state == "closed" and link.sid is None and waiter.is_set()
        assert owui_link.LINKS[7] is replacement and events == ["closed"]

    asyncio.run(run())


def test_research_rechecks_session_after_search_and_releases_slot(monkeypatch):
    import auth
    import work_news

    slots = asyncio.Semaphore(1)
    called = []

    async def search(query):
        called.append(query)
        return {"results": [{"url": "https://example.test/"}], "text": "private"}

    def recheck(request):
        if called:
            raise HTTPException(423)

    monkeypatch.setattr(work_news, "allowed", lambda: None)
    monkeypatch.setattr(work_news, "SLOTS", slots)
    monkeypatch.setattr(work_news, "search_topic", search)
    monkeypatch.setattr(auth, "recheck", recheck)
    with pytest.raises(HTTPException) as refused:
        asyncio.run(work_news.research(work_news.Topic(query="topic"), object()))
    assert refused.value.status_code == 423 and called == ["topic"] and not slots.locked()


def test_retry_rolls_back_changed_epoch_and_deletes_uncommitted_artifact(monkeypatch):
    import mcp_sections

    events = []

    async def save(session, aid, mime, name, remaining):
        events.append(("save", remaining))
        return "temporary"

    def check(uid):
        if events:
            raise HTTPException(409, {"code": "history_changed"})

    async def remove(uid, mid):
        events.append(("remove", uid, mid))

    file = {"id": "test", "mime": "image/png", "name": "example.png"}
    saved = {"retry_artifacts": [file], "files": []}
    monkeypatch.setattr(mcp_sections, "history_row", lambda *_: {})
    monkeypatch.setattr(mcp_sections.operations, "check", check)
    monkeypatch.setattr(mcp_sections, "_save_artifact", save)
    monkeypatch.setattr(mcp_sections.media, "delete_async", remove)
    with closing(sqlite3.connect(":memory:")) as db:
        monkeypatch.setattr(mcp_sections.state, "DB", db)
        operation = core.mcp_retry_file(4, "photo", "record", object(), saved, file, 120)
        with pytest.raises(HTTPException) as changed:
            asyncio.run(execute(operation))
        assert not db.in_transaction and changed.value.detail == {"code": "history_changed"}
        assert events == [("save", 120), ("remove", 4, "temporary")]
        assert saved == {"retry_artifacts": [file], "files": []}


def test_cleaner_cancelled_waiter_never_releases_the_owners_lock():
    async def run():
        lock = asyncio.Lock()
        await lock.acquire()
        key = ("chat", "sample", 1)
        locks = {key: (lock, 1)}
        waiter = asyncio.create_task(execute(core.cleaner_load_context(locks, key, None)))
        await asyncio.sleep(0)
        assert locks[key] == (lock, 2)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert locks[key] == (lock, 1) and lock.locked()
        lock.release()

    asyncio.run(run())


def test_model_catalogue_never_falls_back_to_direct_request_after_cleaner_failure(monkeypatch):
    import cleaner_route
    import connections
    import upstream

    selected = SimpleNamespace(routed=True)

    async def models(conn):
        assert conn is selected
        raise HTTPException(502, {"code": "cleaner"})

    monkeypatch.setattr(connections, "check_reachable", lambda _: None)
    monkeypatch.setattr(cleaner_route, "models", models)
    monkeypatch.setattr(upstream, "request", pytest.fail)
    with pytest.raises(HTTPException) as down:
        asyncio.run(connections.fetch_models(selected))
    assert down.value.status_code == 502 and down.value.detail == {"code": "cleaner"}


def test_mcp_prompt_timeout_preserves_tools_but_cancellation_does_not_cache(monkeypatch):
    import mcp_sources

    cache = {}
    session = SimpleNamespace(sid=5, trimmed=False, instructions=None, capabilities={"prompts": {}})
    deadlines = []

    async def tools(current, timeout):
        assert current is session and timeout == 7
        return [{"name": "lookup"}], 42

    async def prompts(current, deadline):
        assert current is session
        deadlines.append(deadline)
        if len(deadlines) == 1:
            raise asyncio.CancelledError
        raise TimeoutError

    monkeypatch.setattr(mcp_sources, "CACHE", cache)
    monkeypatch.setattr(mcp_sources, "_key", lambda _: (5, "test", 4))
    monkeypatch.setattr(mcp_sources.clock, "NOW", lambda: 10)
    monkeypatch.setattr(mcp_sources, "_tools", tools)
    monkeypatch.setattr(mcp_sources, "_prompts", prompts)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(mcp_sources.catalog(session, 7))
    assert not cache
    item = asyncio.run(mcp_sources.catalog(session, 7))
    assert item.tools == [{"name": "lookup"}] and item.prompts == []
    assert asyncio.run(mcp_sources.catalog(session, 7, refresh=True)) is item
    assert deadlines == [42, 42]


def test_media_cancellation_only_cancels_the_accepted_job(monkeypatch):
    import mcp_sections

    calls = []
    job = "job_" + "1" * 32

    async def ensure():
        calls.append("ensure")

    async def call(session, name, args, **kwargs):
        calls.append((name, args))
        if name == "job_cancel":
            raise HTTPException(409)
        return {"structuredContent": {"id": job}}

    async def interrupted(session, active):
        raise asyncio.CancelledError

    monkeypatch.setattr(mcp_sections, "media_source_item", lambda *args, **kwargs: None)
    monkeypatch.setattr(mcp_sections.operations, "check", lambda uid: None)
    monkeypatch.setattr(mcp_sections, "call", call)
    monkeypatch.setattr(mcp_sections, "_timed_job", interrupted)
    session = SimpleNamespace(ensure=ensure)
    tool = {"name": "transcribe", "jobs": True}
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(mcp_sections.media_result(1, "transcribe", {}, session, tool, [{"name": "job_cancel"}], {}))
    assert calls == ["ensure", ("transcribe", {}), ("job_cancel", {"job_id": job})]


def test_cleaner_manual_aborted_creation_queues_encrypted_cleanup(monkeypatch):
    import cleaner_manual

    uid = 7
    ident = "a" * 32
    base = "https://service.test"
    credentials = (base, "pending", {"id": 8, "token_enc": b"sealed"})

    async def abort(user, address, token, method, path, *, json):
        assert (user, address, method, path, json) == (uid, base, "PUT", "/chats", {"id": ident})
        raise asyncio.CancelledError

    monkeypatch.setattr(cleaner_manual.operations, "check", lambda _: None)
    monkeypatch.setattr(cleaner_manual, "_credentials", lambda *_: credentials)
    monkeypatch.setattr(cleaner_manual, "_call", abort)
    monkeypatch.setattr(cleaner_manual.clock, "NOW", lambda: 42)
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE cleaner_contexts(id,user_id,resource,item_id,connection_id,remote_id,base_url,token_enc,created);
            CREATE TABLE cleaner_deletions(id,user_id,remote_id,base_url,token_enc,queued);
        """)
        monkeypatch.setattr(cleaner_manual.state, "DB", db)
        operation = core.cleaner_create_manual(object(), uid, None, lambda: SimpleNamespace(hex=ident))
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(execute(operation))
        assert not db.execute("SELECT id FROM cleaner_contexts").fetchall()
        assert db.execute("SELECT * FROM cleaner_deletions").fetchall() == [(ident, uid, ident, base, b"sealed", 42)]


def test_open_webui_duplicate_is_rejected_before_issuing_a_session(monkeypatch):
    import owui

    async def signin(account, email, password):
        return {"id": "person"}

    monkeypatch.setattr(owui, "_signin", signin)
    monkeypatch.setattr(owui, "_duplicate", lambda *_: True)
    monkeypatch.setattr(owui, "_session", pytest.fail)
    account = SimpleNamespace(base_url="https://service.test")
    with pytest.raises(HTTPException) as rejection:
        asyncio.run(execute(core.owui_issue_session(account, 4, "user", "", False, None)))
    assert rejection.value.status_code == 409 and rejection.value.detail == owui.EXISTS


def test_knowledge_lookup_releases_slot_on_reader_cancellation(monkeypatch):
    import async_file
    import knowledge_records as records

    slots = asyncio.Semaphore(1)

    async def cancel(worker, *args):
        assert slots.locked()
        raise asyncio.CancelledError

    monkeypatch.setattr(records.db, "reader", lambda _: object())
    monkeypatch.setattr(records.knowledge, "bases", lambda _: [])
    monkeypatch.setattr(records.media, "user_zone", lambda _: timezone.utc)
    monkeypatch.setattr(records.clock, "NOW", lambda: 3600)
    monkeypatch.setattr(async_file, "file_io", cancel)
    operation = core.knowledge_lookup(object(), 6, records.Lookup(mode="deadlines"), slots)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute(operation))
    assert not slots.locked()


def test_mcp_cancelled_audio_transfer_closes_the_stream(monkeypatch):
    import mcp_sections

    aid = "art_" + "4" * 32
    item = {"id": aid, "mime_type": "audio/wav", "name": "sample.wav",
            "download_path": f"/artifacts/{aid}/content"}
    events = []

    async def content():
        yield b"partial"
        raise asyncio.CancelledError

    async def relay(session, artifact, mime, request, *, name):
        assert (artifact, mime, name) == (aid, "audio/wav", "sample.wav")
        stack = AsyncExitStack()
        stack.callback(events.append, "closed")
        return mcp_sections.ArtifactStream(stack, content())

    monkeypatch.setattr(mcp_sections, "relay", relay)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(mcp_sections.speech_audio(object(), {"structuredContent": {"artifacts": [item]}}))
    assert events == ["closed"]


def test_open_webui_rechecks_owner_after_session_issuance_and_revokes_on_rejection(monkeypatch):
    import owui

    target = SimpleNamespace(base_url="https://service.test")
    calls = []

    async def grant(uid, account, body, email, existing, known):
        assert uid == 5 and not existing and account is target
        return account, {"token": "issued"}, {"session_id": "new"}

    async def revoke(account, session_id, token):
        assert account is target
        calls.append((session_id, token))

    def expired(request):
        raise HTTPException(423)

    monkeypatch.setattr(owui, "_replies", SimpleNamespace(candidate=lambda *_: target))
    monkeypatch.setattr(owui, "_login_flow", grant)
    monkeypatch.setattr(owui, "_revoke_issued", revoke)
    monkeypatch.setattr(owui.auth, "recheck", expired)
    operation = core.owui_login_account(object(), 5, SimpleNamespace(email=""), None)
    with pytest.raises(HTTPException) as rejection:
        asyncio.run(execute(operation))
    assert rejection.value.status_code == 423 and calls == [("new", "issued")]
