"""Матрица доступа моста и граница WebSocket без обращения к внешней сети."""
import base64
import hashlib
import json
from pathlib import Path
import struct
from unittest.mock import Mock

import pytest

from studio_agent import agent, native
from studio_agent.native import core


def test_missing_platform_build_is_an_installation_error(tmp_path):
    with pytest.raises(ImportError, match=r"rust/build\.py") as exc:
        native.load(tmp_path)
    assert Path(exc.value.path).parent == tmp_path / native.target()


def test_access_matrix():
    policy = agent.POLICY
    matrix = json.loads(Path(__file__).with_name("access_matrix.json").read_text(encoding="utf-8"))
    operations = [op for group in matrix for op in group["ops"]]
    assert operations[-1] == []
    assert sorted(operations[:-1]) == sorted([*agent.OPS, "open", "unknown"])
    pid, sid = "a" * 16, "b" * 32
    changes = [{}, {"shared_projects": [pid]}, {"shared_projects": ["c" * 16]},
               {"shared_projects": [pid], "shared_readonly": True}, {"shared_projects": [0]},
               {"idle_sec": True}, {"passive": 1}, {"shared_readonly": 0}, {"session": sid.upper()}]
    modes = ((False, False), (True, False), (False, True))
    for group in matrix:
        for op in group["ops"]:
            for extra, expected in zip(changes, group["admit"], strict=True):
                frame = {"op": op, "session": sid, "id": pid, "project": pid, **extra}
                sessions = core.Sessions()
                name, *flags = policy.classify(frame)
                assert name == ("?" if op in ("unknown", []) else op)
                assert flags == group["flags"], (op, extra)
                result = [policy.admit(frame, name, sessions, 1, False, False)]
                sessions.open(sid, 1)
                result.extend(policy.admit(frame, name, sessions, 2, *mode) for mode in modes)
                assert result == expected, (op, extra)
                assert [policy.busy(name, True, *mode) for mode in modes] == group["busy"], op


def test_backpressure_and_flush():
    queue = core.Outbox()
    text = {"t": "ev", "turn": "a", "e": {"k": "text"}}
    done = {"t": "ev", "turn": "a", "e": {"k": "done"}}
    assert queue.push(text, 1)
    assert not queue.push(text, 1)
    assert queue.closing
    for _ in range(32):
        assert queue.push(done, 1)
    assert not queue.push(done, 1)
    assert queue.push(None, 1)
    assert [queue.pop() for _ in range(34)] == [text, *([done] * 32), None]
    assert not queue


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
    state = core.Replay(2)
    place = {"project": "1" * 16, "chat": "a", "project_name": "\udc80"}
    state.missed({"t": "ev", **place, "turn": "t", "e": {"k": "done", "status": "done", "text": "x"}}, 1)
    first = state.take(10, False, False, False, [])
    assert first["items"] == [{**place, "status": "done", "ago": 9}]
    state.missed(first, 20)
    assert state.take(30, True, True, True, [])["items"] == [{**place, "status": "done", "turn": "t", "ago": 29}]
