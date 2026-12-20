"""Паритет с запуском из исходников и граница WebSocket без обращения к внешней сети."""
import base64
import hashlib
import struct
from unittest.mock import Mock

import pytest

from studio_agent import agent, limits, native, reference

core = native.core
pytestmark = pytest.mark.skipif(core is reference, reason="Для проверки соберите ядро через rust/build.py")


def test_access_matrix():
    policies = [module.Policy(agent.OPS, agent.SHARED_OPS, agent.SHARED_READ_OPS,
                              agent.RESTART_SAFE_OPS, limits.OPEN_IDLE_SEC) for module in (reference, core)]
    pid, sid = "a" * 16, "b" * 32
    changes = [{}, {"shared_projects": [pid]}, {"shared_projects": ["c" * 16]},
               {"shared_projects": [pid], "shared_readonly": True}, {"shared_projects": [0]},
               {"idle_sec": True}, {"passive": 1}, {"shared_readonly": 0}, {"session": sid.upper()}]
    for op in [*agent.OPS, "open", "unknown", []]:
        for extra in changes:
            frame = {"op": op, "session": sid, "id": pid, "project": pid, **extra}
            results = []
            for module, policy in zip((reference, core), policies):
                sessions = module.Sessions()
                name, *flags = policy.classify(frame)
                result = [name, flags, policy.admit(frame, name, sessions, 1, False, False)]
                sessions.open(sid, 1)
                for exiting, restarting in ((False, False), (True, False), (False, True)):
                    result.append(policy.admit(frame, name, sessions, 2, exiting, restarting))
                    result.append(policy.busy(name, True, exiting, restarting))
                results.append(result)
            assert results[0] == results[1], (op, extra)


def test_backpressure_and_flush():
    queues = [module.Outbox() for module in (reference, core)]
    for queue in queues:
        assert queue.push({"t": "ev", "turn": "a", "e": {"k": "text"}}, 1)
        assert not queue.push({"t": "ev", "turn": "a", "e": {"k": "text"}}, 1)
        assert queue.closing
        for _ in range(32):
            assert queue.push({"t": "ev", "turn": "a", "e": {"k": "done"}}, 1)
        assert not queue.push({"t": "ev", "turn": "a", "e": {"k": "done"}}, 1)
        assert queue.push(None, 1)
    assert [queues[0].pop() for _ in range(34)] == [queues[1].pop() for _ in range(34)]
    assert not any(queues)


def handshake(limit=128):
    socket = core.Socket("ws://127.0.0.1:8000/api/agent/link", "Bearer test", "studio-agent/test", limit)
    request = socket.output()
    assert request.startswith(b"GET /api/agent/link HTTP/1.1\r\n")
    assert b"authorization: bearer test\r\n" in request.lower()
    key, = [line.split(b": ")[1] for line in request.splitlines() if line.lower().startswith(b"sec-websocket-key:")]
    digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
    response = (b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
                b"Sec-WebSocket-Accept: " + base64.b64encode(digest) + b"\r\n\r\n")
    assert not socket.feed(response[:17])
    assert socket.feed(response[17:])
    return socket


def test_socket_fragmentation_ping_close_and_masking():
    socket = handshake()
    socket.feed(b"\x01\x02ab\x89\x01p\x80\x02cd")
    assert socket.next()[0] == "abcd"
    assert socket.output()[:2] == b"\x8a\x81"
    socket.send("ok")
    assert socket.output()[:2] == b"\x81\x82"
    socket.ping(73)
    assert socket.output()[:2] == b"\x89\x88"
    socket.feed(b"\x8a\x08" + struct.pack(">Q", 73) + b"\x88\x02" + struct.pack(">H", 4403))
    assert socket.next()[2] == 73
    assert socket.next()[1] == 4403


def test_socket_size_limit_and_redacted_redirect_error():
    socket = handshake(3)
    socket.feed(b"\x01\x02ab\x80\x02cd")
    with pytest.raises(ConnectionError):
        socket.next()
    socket = core.Socket("wss://studio.example.com/api/agent/link", "Bearer test", "studio-agent/test", 128)
    socket.output()
    with pytest.raises(ConnectionError) as exc:
        socket.feed(b"HTTP/1.1 302 Found\r\nLocation: https://example.net/private\r\n\r\n")
    assert "private" not in str(exc.value) and "test" not in str(exc.value)


def test_only_boolean_capabilities_enable_replay():
    machine = Mock()
    connection = core.Connection()
    assert connection.welcome(machine, {"completions": 1}) is None
    machine.completions.assert_not_called()
    connection.welcome(machine, {"completions": True, "open_asks": "yes", "pending_asks": True})
    machine.completions.assert_called_once_with(asks=True, open_asks=False, turns=False)


def test_replay_drops_text_and_keeps_unpaired_surrogates():
    for engine in (reference, core):
        state = engine.Replay(2)
        place = {"project": "1" * 16, "chat": "a", "project_name": "\udc80"}
        state.missed({"t": "ev", **place, "turn": "t", "e": {"k": "done", "status": "done", "text": "x"}}, 1)
        first = state.take(10, False, False, False, [])
        assert first["items"] == [{**place, "status": "done", "ago": 9}]
        state.missed(first, 20)
        assert state.take(30, True, True, True, [])["items"] == [{**place, "status": "done", "turn": "t", "ago": 29}]
