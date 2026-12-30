"""Исполнение операций Rust в контексте вызывающей задачи asyncio."""
import asyncio
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

import bridge
from studio_native import core, execute


def test_stream_limit_includes_empty_chunks_and_stops_before_next_read():
    async def stream(overflow):
        yield b""
        yield b"a"
        yield bytearray(b"bc")
        yield b""
        if overflow:
            yield b"d"
            pytest.fail("read past the first overflowing chunk")

    async def scenario():
        assert await execute(core.read_limited(stream(False), 3)) == b"abc"
        assert await execute(core.read_limited(stream(True), 3)) is None

    asyncio.run(scenario())


def test_stream_disconnect_keeps_original_exception():
    failure = ConnectionError("interrupted")

    async def stream():
        yield b"one"
        raise failure

    async def scenario():
        with pytest.raises(ConnectionError) as caught:
            await execute(core.read_limited(stream(), 4))
        assert caught.value is failure

    asyncio.run(scenario())


def test_reopen_once_in_callers_task_and_context(monkeypatch):
    import code_transport as code

    trace = []
    viewer = ContextVar("viewer")
    request = SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=12)))
    agent = dict(id=45, user_id=12, has_pin=False)

    async def scenario():
        current = asyncio.current_task()
        viewer.set(12)

        async def call():
            assert asyncio.current_task() is current
            assert viewer.get() == 12
            trace.append("query")
            if len(trace) == 1:
                error = code._refuse(409, "closed", "closed")
                error.agent_id = 45
                raise error
            return "answer"

        async def ask(req, aid, op, **options):
            assert req is request and aid == 45 and op == "open"
            assert options == dict(passive=True, quiet=True, reply_timeout=5, while_locked=True, pin=None)
            assert asyncio.current_task() is current
            trace.append(op)
            await asyncio.sleep(0)

        monkeypatch.setattr(code, "ask", ask)
        monkeypatch.setattr(code, "_event", lambda req, row, op: trace.append("record"))
        plan = core.workspace_reopen(request, agent, call, True)
        assert await execute(plan) == "answer"
        with pytest.raises(RuntimeError):
            await execute(plan)

    asyncio.run(scenario())
    assert trace == ["query", "open", "record", "query"]


@pytest.mark.parametrize("sent", [False, True])
def test_cancel_bridge_request_releases_pending_without_offline(sent):
    async def scenario():
        started = asyncio.Event()
        link = SimpleNamespace(pending={})

        async def send(frame):
            assert frame["id"] == "req" and link.pending["req"]
            started.set()
            if not sent:
                await asyncio.Future()

        link.send = send
        plan = core.bridge_call({2: link}, 2, "projects", "session", {}, (60, 60),
                                (lambda _: "req", bridge.Offline, bridge._refusal))
        running = asyncio.create_task(execute(plan))
        await started.wait()
        running.cancel("test")
        with pytest.raises(asyncio.CancelledError) as caught:
            await running
        assert caught.value.args == ("test",)
        assert not link.pending

    asyncio.run(scenario())


def test_cancelling_duplicate_keeps_first_request_and_its_receipt():
    async def scenario():
        started = asyncio.Event()
        key = ("one",)
        first = asyncio.get_running_loop().create_future()
        record = SimpleNamespace(task=first, op="turn", at=4)
        records = {key: record}

        def shield(task):
            started.set()
            return asyncio.shield(task)

        plan = core.bridge_wait_receipt(records, key, lambda: 5, 600, 100, shield)
        duplicate = asyncio.create_task(execute(plan))
        await started.wait()
        duplicate.cancel()
        with pytest.raises(asyncio.CancelledError):
            await duplicate
        assert records[key] is record and not first.done()
        first.set_result({"id": "ok"})
        assert await execute(core.bridge_wait_receipt(records, key, lambda: 6, 600, 100, shield)) == (
            "turn", {"id": "ok"})

    asyncio.run(scenario())


def test_pair_save_recomputes_stale_snapshots_then_commits_on_event_loop(monkeypatch):
    import mirror_groups

    states = {"a": 1}, {"b": 2}
    settings = 120, False, {}
    addresses = ()
    snapshots = iter((1, 2, 3))
    commits = []

    monkeypatch.setattr(mirror_groups, "snapshot", lambda x, y: (x, y, next(snapshots)))
    monkeypatch.setattr(mirror_groups, "compute", lambda snap, a, b: (snap[2], a, b))

    async def scenario():
        owner = asyncio.current_task()

        def save(db, ids, prepared, options, roots):
            assert asyncio.current_task() is owner
            assert ids == (7, 9) and options == settings and roots == addresses
            commits.append(prepared)
            return prepared[0] is None

        checks = SimpleNamespace(save_pair=save)
        await execute(core.mirror_record_pair(None, (7, 9), states, settings, addresses, checks))

    asyncio.run(scenario())
    assert commits == [((7, 9, n), (n, *states)) for n in (1, 2, 3)] + [(None, states)]


def test_incomplete_mirror_transfer_aborts_before_releasing_destination(monkeypatch):
    import project_mirrors as mirrors

    events = []
    progress = {}
    transfer = SimpleNamespace(begin=lambda current: True)
    checks = SimpleNamespace(transfer=lambda *args: transfer)
    monkeypatch.setattr(mirrors, "_checks", checks)
    monkeypatch.setattr(mirrors, "_release", lambda target: events.append(("release", target)))

    async def send(request, aid, op, **args):
        events.append((op, aid))
        assert args["background"] is True
        if op == "mirror_begin":
            raise asyncio.CancelledError("cancelled")
        assert op == "mirror_abort" and args["timeout"] == 5

    monkeypatch.setattr(mirrors, "_ask", send)
    source = {"id": 11, "agent": 1, "project": "test"}
    with pytest.raises(asyncio.CancelledError, match="cancelled"):
        asyncio.run(mirrors._sync(None, source, {"agent": 2}, None, progress, SimpleNamespace(to={})))
    assert events == [("mirror_begin", 2), ("mirror_abort", 2), ("release", 2)]
    assert "state" not in progress
