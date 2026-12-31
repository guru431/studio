"""Серверные операции Rust API 19 на границах ожидания, отмены и отзыва прав."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import admin
import bridge
import clock
import code_files
import code_transport
import help as help_page
import ldap_auth
import project_mirrors
import screenlock
import studio_cli
import studio_cli_api
import trash
from conftest import T0
from studio_native import core, execute, scoped


def test_cancel_before_enter_does_not_create_pending_work():
    async def run():
        slot = asyncio.Semaphore(0)
        created = []

        def start():
            created.append(True)
            return asyncio.sleep(0)

        task = asyncio.create_task(scoped(slot, start))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert created == []

    asyncio.run(run())


def test_shutdown_uses_all_tasks_available_at_exit():
    async def run():
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def watch():
            try:
                started.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                stopped.set()

        loops = []
        close = core.service_cancel(loops)
        loops.append(asyncio.create_task(watch()))
        await asyncio.wait_for(started.wait(), timeout=5)
        await execute(close)
        assert loops[0].cancelled() and stopped.is_set()

    asyncio.run(run())


def test_cancel_probe_releases_flag_without_sending_reply(monkeypatch):
    agent = SimpleNamespace(agent_id=7, user_id=11, hello={"studio": True},
                            last_studio_probe=0, studio_checking=False)
    monkeypatch.setattr(bridge, "LINKS", {7: agent})
    monkeypatch.setattr(clock, "NOW", lambda: T0)
    monkeypatch.setattr(studio_cli, "info", lambda uid: {"model": "example"})

    async def run():
        started = asyncio.Event()

        async def probe(uid):
            assert uid == 11 and agent.studio_checking
            started.set()
            await asyncio.Future()

        monkeypatch.setattr(studio_cli_api, "probe", probe)
        work = asyncio.create_task(bridge._studio_check(agent, "sample", True))
        await asyncio.wait_for(started.wait(), timeout=5)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await work
        assert not agent.studio_checking

    asyncio.run(run())


def test_watch_registered_before_call_removed_on_cancellation(monkeypatch):
    watched = {}
    monkeypatch.setattr(bridge, "WATCHERS", watched)
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=12), digest="session"), headers={})

    async def ask(req, aid, op, **options):
        assert len(watched[aid, "chat"]) == 1
        assert options == {"chat": "chat", "project": "demo", "quiet": True}
        raise asyncio.CancelledError("cancel")

    monkeypatch.setattr(code_transport, "ask", ask)
    with pytest.raises(asyncio.CancelledError, match="cancel"):
        asyncio.run(code_transport._watched(request, 5, "chat", "watch", quiet=True, project="demo"))
    assert not watched


def test_directory_change_drops_stale_reply(monkeypatch):
    configs = iter(("before", "after"))
    monkeypatch.setattr(ldap_auth, "settings", lambda: next(configs))
    with pytest.raises(ldap_auth.Unavailable):
        asyncio.run(ldap_auth.query(lambda config, ids: set(ids), ["item"]))


def test_directory_outage_retries_but_cancellation_exits(monkeypatch):
    events = []

    async def unavailable():
        events.append("query")
        raise ldap_auth.Unavailable()

    async def delay(period):
        events.append(period)
        if len(events) == 4:
            raise asyncio.CancelledError()

    monkeypatch.setattr(ldap_auth, "configured", lambda: True)
    monkeypatch.setattr(ldap_auth, "sync_access", unavailable)
    monkeypatch.setattr(clock, "SLEEP", delay)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(ldap_auth.watch())
    assert events == ["query", ldap_auth.CHECK_SEC] * 2


def test_backup_monitor_recovers_after_failure(monkeypatch):
    events = []

    def report():
        events.append("report")
        if len(events) == 1:
            raise RuntimeError()

    async def delay(period):
        events.append(period)
        if len(events) >= 5:
            raise asyncio.CancelledError()

    monkeypatch.setattr(admin, "notify_failed_check", report)
    monkeypatch.setattr(admin, "notify_stale_copy", lambda: events.append("age"))
    monkeypatch.setattr(clock, "SLEEP", delay)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(admin._watch_checks())
    assert events == ["report", admin.CHECK_WATCH_SEC, "report", "age", admin.CHECK_WATCH_SEC]


def test_trash_empty_checks_session_after_password(monkeypatch):
    calls = []
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=12), digest="session"))

    async def confirm(uid, password, reason, *, digest):
        calls.append((uid, digest))

    def expired(req):
        calls.append(req)
        raise HTTPException(401, {"code": "login"})

    monkeypatch.setattr(trash.auth, "confirm_password", confirm)
    monkeypatch.setattr(trash.auth, "recheck", expired)
    with pytest.raises(HTTPException) as error:
        asyncio.run(trash.empty(trash.Confirm(), request))
    assert error.value.status_code == 401
    assert calls == [(12, "session"), request]


def test_passkey_origin_bound_and_consumed_on_failure(monkeypatch, studio):
    monkeypatch.setattr(screenlock, "CHALLENGES", {})
    monkeypatch.setattr(clock, "NOW", lambda: T0)
    monkeypatch.setattr(screenlock, "_rp", lambda request: ("studio.example", "https://studio.example"))
    screenlock._issue("digest", "sign_in", "https://studio.example")
    other = screenlock._issue("digest", "sign_in", "https://other.example")
    with pytest.raises(HTTPException) as error:
        screenlock.verify_sign_in(None, 11, "digest", {})
    assert error.value.status_code == 403
    assert screenlock._take("digest", "sign_in", "https://studio.example") is None
    assert screenlock._take("digest", "sign_in", "https://other.example") == other


@pytest.mark.parametrize("computer", [False, True])
def test_mirror_diff_does_not_treat_revoked_device_as_deleted_file(monkeypatch, computer):
    mirrors = project_mirrors
    row = {"agent": 2, "root": "folder"}
    monkeypatch.setattr(mirrors, "_pair", lambda *args: ({}, row))

    async def read_body(*args):
        return SimpleNamespace(path="demo.txt")

    async def address(*args):
        return row, {"name": "sample"}

    async def read(request, aid, op, **kwargs):
        assert kwargs["path"] == "demo.txt"
        if aid == 2:
            raise HTTPException(404, {"computer": computer})
        return {"text": "source"}

    monkeypatch.setattr(mirrors, "_body", read_body)
    monkeypatch.setattr(mirrors, "_address", address)
    monkeypatch.setattr(mirrors, "_ask", read)
    operation = mirrors.file_diff(1, "project", 12, None)
    if computer:
        with pytest.raises(HTTPException) as error:
            asyncio.run(operation)
        assert error.value.detail == {"computer": True}
    else:
        assert asyncio.run(operation) == {"before": "", "after": "source"}


def test_mirror_locate_rechecks_owner_after_inventory(monkeypatch):
    calls = []

    def owner(*args):
        calls.append("owner")
        if len(calls) > 1:
            raise HTTPException(404)

    async def inventory(*args):
        calls.append("inventory")
        return {}

    monkeypatch.setattr(bridge, "LINKS", {})
    monkeypatch.setattr(project_mirrors, "_owner", owner)
    monkeypatch.setattr(project_mirrors, "_listing", lambda *args: {"items": []})
    monkeypatch.setattr(project_mirrors, "_inventories", inventory)
    with pytest.raises(HTTPException):
        asyncio.run(project_mirrors.locate(1, "demo", None))
    assert calls == ["owner", "inventory", "owner"]


def test_image_is_not_returned_when_session_closes_during_decode(monkeypatch):
    seen = []
    request = object()

    def authorize(req, aid, pid):
        assert req is request
        seen.append((aid, pid))

    async def read(req, aid, op, **args):
        assert req is request
        assert args == {"project": "demo", "path": "example.png"}
        seen.append(op)
        return {"source": "image"}

    def decode(payload):
        seen.append(payload["source"])
        return b"data", "image/png"

    def expired(req, aid):
        assert req is request
        seen.append(aid)
        raise HTTPException(409, {"code": "closed"})

    monkeypatch.setattr(code_transport, "project_request", authorize)
    monkeypatch.setattr(code_transport, "ask", read)
    monkeypatch.setattr(code_transport, "response_ready", expired)
    monkeypatch.setattr(code_files, "_image_bytes", decode)
    with pytest.raises(HTTPException) as error:
        asyncio.run(code_files.file_image(14, "demo", SimpleNamespace(path="example.png"), request))
    assert error.value.detail == {"code": "closed"}
    assert seen == [(14, "demo"), "raw", "image", 14]


def test_preview_preserves_limit_and_releases_slot(monkeypatch):
    slots = asyncio.Semaphore(1)
    link = SimpleNamespace(hello={"file_read_parts": True})

    async def read(*args, **kwargs):
        assert kwargs["quiet"]
        raise HTTPException(413)

    async def preview(*args):
        assert slots.locked()
        raise HTTPException(413, {"code": "too_large"})

    monkeypatch.setattr(bridge, "LINKS", {7: link})
    monkeypatch.setattr(code_transport, "project_request", lambda *_: None)
    monkeypatch.setattr(code_transport, "ask", read)
    monkeypatch.setattr(code_files, "PREVIEW_SLOTS", slots)
    monkeypatch.setattr(code_files, "_text_preview", preview)
    with pytest.raises(HTTPException) as error:
        asyncio.run(code_files.read(7, "demo", SimpleNamespace(path="sample.txt", preview=True), None))
    assert error.value.detail == {"code": "too_large", "max_bytes": code_files.FILE_PREVIEW_MAX}
    assert not slots.locked()


def test_help_cancelled_during_lookup_closes_session(monkeypatch):
    events = []

    async def lookup(session):
        events.append("lookup")
        raise asyncio.CancelledError()

    async def close():
        events.append("close")

    monkeypatch.setattr(help_page.mcp, "row", lambda uid, sid: {"id": sid})
    monkeypatch.setattr(help_page.mcp, "Session", lambda *args, **kw: SimpleNamespace(close=close))
    monkeypatch.setattr(help_page, "guides", lookup)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute(core.help_read_resource(1, SimpleNamespace(sid=7, uri="file:///guide"))))
    assert events == ["lookup", "close"]
