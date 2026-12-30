"""Ожидание, выдача блоков и отмена на границе Rust и asyncio."""
import asyncio
from types import SimpleNamespace

import pytest

import account_mail
import auth
import clock
import email_accounts
import media
import state
import takeout
from conftest import T0, make_user
from studio_native import core, execute, stream, within


@pytest.mark.parametrize("stop", ["close", "throw", "cancel", "end"])
def test_disk_stream_reads_only_on_demand_and_finalizes_in_reader(stop, monkeypatch):
    trace = []
    monkeypatch.setattr(clock, "NOW", lambda: T0)

    async def scenario():
        held = SimpleNamespace(status="active", finish=lambda now: trace.append(("finish", now)))
        reading = asyncio.Event()
        current = asyncio.current_task()

        async def source():
            try:
                yield b"first"
                trace.append("next")
                if stop == "cancel":
                    reading.set()
                    await asyncio.Future()
                yield b"second"
            finally:
                await asyncio.sleep(0)
                trace.append("closed")

        blocks = source()
        output = stream(core.disk_file_stream(held, blocks, await anext(blocks)))
        assert await anext(output) == b"first"
        assert not trace
        if stop == "throw":
            failure = ConnectionError("consumer")
            with pytest.raises(ConnectionError) as caught:
                await output.athrow(failure)
            assert caught.value is failure
        elif stop == "cancel":
            task = asyncio.create_task(anext(output))
            await reading.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif stop == "end":
            assert await anext(output) == b"second" and held.touched == T0
            assert await anext(output, None) is None
        await output.aclose()
        assert held.status == ("done" if stop == "end" else "active")
        assert asyncio.current_task() is current

    asyncio.run(scenario())
    expected = [("finish", T0), "closed"] if stop in ("close", "throw") else ["next", "closed", ("finish", T0)]
    assert trace == expected


def test_cancel_nested_operation_leaves_semaphore_and_preserves_cancellation():
    async def scenario():
        slot = asyncio.Semaphore(1)
        waiting = asyncio.Event()

        async def parts():
            waiting.set()
            await asyncio.Future()
            yield b""

        def read(_, source):
            return core.read_limited(source, 1)

        task = asyncio.create_task(within(slot, read, parts()))
        await waiting.wait()
        assert slot.locked()
        task.cancel("client closed")
        with pytest.raises(asyncio.CancelledError, match="client closed"):
            await task
        assert not slot.locked()

    asyncio.run(scenario())


def test_export_close_between_file_header_and_bytes_releases_handle(studio, monkeypatch):
    uid = make_user(studio, "export-user")
    mid = media.save(uid, b"example", "audio/mpeg", "sample.mp3")
    state.DB.execute(
        "INSERT INTO speeches(id,user_id,connection_id,model,voice,text,media_id,duration,state,detail,created,finished) "
        "VALUES ('item',?,1,'m','v','t',?,1,'done','',?,?)", (uid, mid, T0, T0))
    opened = []
    original = media.open_summed

    def track(*args):
        data = original(*args)
        opened.append(data[0])
        return data

    monkeypatch.setattr(media, "open_summed", track)

    async def scenario():
        mark = takeout.RUNNING[uid] = object()
        sections = ("speech",)
        output = takeout._stream(uid, sections, takeout._media_rows(uid, sections), mark)
        while not opened:
            await anext(output)
        assert not opened[0].closed and takeout.RUNNING[uid] is mark
        await output.aclose()
        assert opened[0].closed and uid not in takeout.RUNNING

    studio.c.portal.call(scenario)


def test_cancelled_mail_code_is_removed_before_cancellation_returns(studio, monkeypatch):
    uid = make_user(studio, "code-user")
    monkeypatch.setattr(auth, "client_ip", lambda request: "192.0.2.1")
    monkeypatch.setattr(account_mail, "configured", lambda config: True)
    sent = asyncio.Event()

    async def send(*args):
        sent.set()
        await asyncio.Future()

    monkeypatch.setattr(account_mail, "send", send)

    async def scenario():
        task = asyncio.create_task(email_accounts.login_code(uid, object(), "/"))
        await sent.wait()
        select = "SELECT 1 FROM email_tokens WHERE user_id = ?"
        assert state.DB.execute(select, (uid,)).fetchone()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not state.DB.execute(select, (uid,)).fetchone()

    studio.c.portal.call(scenario)


def test_cli_non_success_never_reads_or_forwards_response_body():
    async def scenario():
        response = SimpleNamespace(status_code=401, headers={"content-type": "text/event-stream"})
        assert await execute(core.cli_forward_response(response, object(), "request")) == 401

    asyncio.run(scenario())


def test_cli_chunks_are_sent_in_order_with_one_end():
    frames = []

    async def messages():
        yield b"x" * 65537
        assert len(frames) == 3
        yield b"y"

    async def send(frame):
        await asyncio.sleep(0)
        frames.append(frame)

    response = SimpleNamespace(status_code=200, headers={"content-type": "text/event-stream"}, aiter_bytes=messages)
    assert asyncio.run(execute(core.cli_forward_response(response, SimpleNamespace(send=send), "request"))) == 200
    assert frames[0] == dict(t="studio_api", id="request", status=200, stream=True)
    assert [f["data"] for f in frames[2:-1]] == ["eA==", "eQ=="]
    assert frames[-1] == dict(t="studio_api", id="request", end=True)


def test_shutdown_continues_after_failure_but_user_cleanup_propagates(monkeypatch, caplog):
    import sys
    from types import ModuleType
    import lifecycle

    calls = []
    hooks = ("hook_test.stop", "hook_test.drop")
    module = ModuleType("hook_test")

    async def stop(uid):
        calls.append(("stop", uid))
        await asyncio.sleep(0)
        raise ValueError("private message")

    module.stop = stop
    module.drop = lambda uid: calls.append(("drop", uid))
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(lifecycle, "SHUTDOWN", hooks)
    asyncio.run(lifecycle.run(hooks, 7))
    assert calls == [("stop", 7), ("drop", 7)]
    assert "hook_test.stop" in caplog.text and "private message" not in caplog.text
    with pytest.raises(ValueError):
        asyncio.run(lifecycle.run(list(hooks), 8))
    assert calls[-1] == ("stop", 8)


def test_second_cancel_waits_for_resource_and_disposes_once(monkeypatch):
    import async_file

    disposed = []
    resource = object()

    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def thread(fn, *args):
            if fn is open:
                started.set()
                await release.wait()
                return resource
            return fn(*args)

        monkeypatch.setattr(asyncio, "to_thread", thread)
        task = asyncio.create_task(async_file.file_io(open, dispose=disposed.append))
        await started.wait()
        task.cancel("first")
        await asyncio.sleep(0)
        task.cancel("second")
        await asyncio.sleep(0)
        assert not task.done() and not disposed
        release.set()
        with pytest.raises(asyncio.CancelledError, match="first"):
            await task

    asyncio.run(scenario())
    assert disposed == [resource]


def test_process_failure_closes_both_pipes_even_if_child_has_exited():
    import async_file

    events = []
    failure = OSError("pipe")

    async def communicate():
        raise failure

    def kill():
        raise ProcessLookupError

    def pipe(fd):
        return SimpleNamespace(close=lambda: events.append(fd))

    async def wait():
        events.append("wait")

    proc = SimpleNamespace(communicate=communicate, kill=kill, wait=wait,
                           _transport=SimpleNamespace(get_pipe_transport=pipe))
    with pytest.raises(OSError) as exc:
        asyncio.run(async_file.communicate(proc, None))
    assert exc.value is failure
    assert events == [1, 2, "wait"]


def test_https_request_cancellation_closes_socket_after_write(monkeypatch):
    import site_https

    sent, closed = [], []

    async def scenario():
        started = asyncio.Event()

        async def drain():
            started.set()
            await asyncio.Future()

        async def connect(path, **options):
            assert path == site_https.HOST_DIR / "apply.sock" and options == {"limit": 4096}
            return object(), SimpleNamespace(write=sent.append, drain=drain, close=lambda: closed.append(True))

        monkeypatch.setattr(asyncio, "open_unix_connection", connect, raising=False)
        request = asyncio.create_task(site_https._apply({"action": "clear"}))
        await asyncio.sleep(0)
        if request.done():
            await request
        assert started.is_set()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

    asyncio.run(scenario())
    assert sent == [core.service_https_message({"action": "clear"})]
    assert closed == [True]


def test_catalogue_result_is_ignored_when_bridge_is_replaced(monkeypatch):
    import agents
    import bridge
    import claude_code

    original = SimpleNamespace(agent_id=7, hello={})
    replacement = SimpleNamespace(agent_id=7, hello={})
    monkeypatch.setattr(bridge, "LINKS", {7: original})

    async def fetch(request, aid, operation, **options):
        assert aid == 7 and operation == "models"
        assert options == {"passive": True, "quiet": True, "engine": "codex"}
        bridge.LINKS[aid] = replacement
        return {"models": [{"id": "stale"}]}

    monkeypatch.setattr(claude_code, "ask", fetch)
    monkeypatch.setattr(bridge, "parse_hello", lambda *args: pytest.fail("stale catalogue"))
    asyncio.run(agents._refresh_catalog(object(), original, "codex"))
    assert not original.hello and not replacement.hello


def test_mirror_inventory_keeps_order_and_releases_slots_on_refusal(monkeypatch):
    from fastapi import HTTPException
    import project_mirrors

    active = set()
    high = 0

    async def read(request, agent):
        nonlocal high
        aid = agent["id"]
        active.add(aid)
        high = max(high, len(active))
        try:
            await asyncio.sleep(0)
            if aid == 3:
                raise HTTPException(409, {"code": "closed"})
            return {str(aid): aid}, True
        finally:
            active.remove(aid)

    monkeypatch.setattr(project_mirrors, "_catalog", read)
    agents = [{"id": aid} for aid in range(1, 10)]
    result = asyncio.run(project_mirrors._inventories(object(), agents))
    assert list(result) == list(range(1, 10))
    assert high == 4 and not active
    assert result[3] == "locked"
    assert result[9] == ({"9": 9}, True)


def test_user_deletion_cannot_cross_unfinished_storage_cleanup(studio, monkeypatch):
    import account
    import history
    import lifecycle
    import operations

    uid = make_user(studio, "cancel-erase")
    attempts = []

    async def disconnect(owner):
        assert owner == uid

    async def stop_here(owner):
        assert owner == uid
        attempts.append(owner)
        raise asyncio.CancelledError

    monkeypatch.setattr(lifecycle, "disconnect", disconnect)
    monkeypatch.setattr(history, "delete_all", stop_here)

    async def scenario():
        with pytest.raises(asyncio.CancelledError):
            await account.delete_user_data(uid)
        row = state.DB.execute("SELECT disabled FROM users WHERE id=?", (uid,)).fetchone()
        assert row and row[0] == 1
        assert not state.DB.in_transaction
        operations.check(uid, allow_disabled=True)

    studio.c.portal.call(scenario)
    assert attempts == [uid]
