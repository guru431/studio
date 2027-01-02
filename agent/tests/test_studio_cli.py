"""Поставка по запросу, изоляция профилей и локальный транспорт Studio CLI."""
import asyncio
import base64
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from claude_agent_sdk._internal import sessions as sdk_sessions

from fake_sdk import FakeFactory, delta, result_ok
from studio_agent import app, projects, store, studio_cli, studio_install, turns
from test_agent import CHAT, agent, req, root
from turn_events import bare


def model_frame():
    env = {**dict.fromkeys(studio_cli.MODELS, "qwen-flash-next"), **dict.fromkeys(studio_cli.FLAGS, "1"),
           "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1048576", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32768",
           "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "934000", "CLAUDE_CODE_EFFORT_LEVEL": "high", "API_TIMEOUT_MS": "30000"}
    return req("turn", project=projects.pid("demo"), chat=CHAT, text="Hello", model="qwen-flash-next", engine="studio",
               studio_settings={"env": env}, studio_turn="a" * 32)


def local_runner(agent, home, executable, **kwargs):
    runner = turns.Runner(agent.emit, choices=store.Choices(home / "studio-cli"), cli_path=executable,
                          find_cli=lambda: None, **kwargs)
    agent.studio = studio_install.Installation(home, runner, agent.emit)
    agent.studio.state = "ready"
    return runner


async def test_two_profiles_and_model_settings_are_independent(agent, home, monkeypatch):
    personal = home / "personal"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(personal))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "local-test-value")
    factory = FakeFactory([delta("OK"), result_ok()])
    folder = home / "studio-cli"
    folder.mkdir()
    exe = folder / "test-cli"
    exe.touch()
    runner = local_runner(agent, home, exe, factory=factory)
    await agent.handle(req("open", pin=None))
    frame = model_frame()
    result = bare((await agent.handle(frame))[0])
    assert result["data"]["turn"] == frame["studio_turn"]
    assert sdk_sessions._get_claude_config_home_dir() == personal
    await runner._turns[CHAT].task
    assert len(factory.options) == 1
    options = factory.options[0]
    assert options.cli_path == exe and options.setting_sources == [] and options.strict_mcp_config
    assert options.env["CLAUDE_CONFIG_DIR"] == str(folder / ".claude")
    assert options.env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert json.loads(options.settings) == frame["studio_settings"]
    assert not (folder / ".claude/settings.json").exists()
    assert not personal.exists() and not agent.runner.choices.path.exists()
    assert os.environ["ANTHROPIC_API_KEY"] == "local-test-value"
    assert agent.hello()["claude_installed"] is False
    assert agent.hello()["studio_install"] == "ready"

    async def lookup():
        return await asyncio.to_thread(sdk_sessions._get_claude_config_home_dir)

    with studio_cli.scope(runner, agent.studio_api):
        private = asyncio.create_task(lookup())
    assert await asyncio.gather(private, lookup()) == [folder / ".claude", personal]
    frame["studio_settings"]["env"]["PATH"] = "foreign"
    assert bare((await agent.handle(frame))[0])["code"] == "invalid"


async def test_install_requires_explicit_choice_then_rechecks_periodically(home, monkeypatch):
    frames = []
    replies = iter([{"allowed": True}, {"warning": "network"}, {"model": "demo", "context": 1048576}, None])
    ctrl = app.Controller(home)
    ctrl.state = "online"

    def send(frame):
        frames.append(frame)
        if frame["t"] == "studio_check":
            install.checked({"id": frame["id"], "info": next(replies)})

    def build(stage, _arch, _stop):
        for path in studio_install.binaries(stage):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            path.chmod(0o755)

    monkeypatch.setattr(studio_install, "build", build)
    install = ctrl.studio = studio_install.Installation(home, SimpleNamespace(), send)
    install.welcome({"allowed": True})
    assert not install.home.exists() and install.state == "available" and not frames
    await install.check(install=True)
    await install.task
    assert install.marker.is_file()
    assert [f["probe"] for f in frames if f["t"] == "studio_check"] == [False, True]
    assert ctrl.studio_status()["state"] == "warning"
    assert "Предупреждение" in studio_install.describe(ctrl.studio_status())
    checked = []

    async def pause(seconds):
        assert seconds == 900
        checked.append(ctrl.studio_status())
        if len(checked) == 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await install.monitor(sleep=pause)
    assert checked[0] == {"model": "demo", "context": 1048576, "state": "ready"}
    assert "1 048 576" in studio_install.describe(checked[0])
    assert checked[1] == {"state": "denied"}
    assert studio_install.Installation(home, SimpleNamespace(), send).state == "ready"


async def test_upgrade_is_only_for_an_installed_and_authorized_copy(home, monkeypatch):
    folder = home / "studio-cli"
    folder.mkdir()
    (folder / "installed").write_text("previous")
    install = studio_install.Installation(home, SimpleNamespace(), lambda _: None)
    calls = []
    monkeypatch.setattr(install, "start", lambda: calls.append(True))
    install.welcome(None)
    install.welcome({"allowed": False})
    assert not calls
    install.welcome({"allowed": True})
    assert calls == [True]


async def test_local_install_rechecks_access_before_download(home, monkeypatch):
    def send(frame):
        install.checked({"id": frame["id"], "info": None})

    install = studio_install.Installation(home, SimpleNamespace(), send)
    monkeypatch.setattr(install, "start", lambda: pytest.fail("installation after revocation"))
    install.welcome({"allowed": True})
    await install.check(install=True)
    assert install.info is None and not install.home.exists()


@pytest.mark.integration
@pytest.mark.parametrize("probe", [False, True])
async def test_local_messages_relay_is_bound_to_one_turn_and_streams(home, probe):
    calls = []

    def send(frame):
        if not frame.get("cancel"):
            calls.append(frame)
            for data in ({"status": 200, "stream": True}, {"data": "ZGF0YTogb2sKCg=="}, {"end": True}):
                relay.receive({"id": frame["id"], **data})
        return True

    relay = studio_cli.Relay(send)
    profile = studio_cli.Profile(home / ".claude", home, relay, {} if probe else model_frame())
    await profile.start()
    try:
        env = profile.environment({"ANTHROPIC_API_KEY": "personal", "CLAUDE_CODE_OAUTH_TOKEN": "personal"})
        assert "personal" not in str(env)
        port = profile.server.sockets[0].getsockname()[1]
        for token in ("bad", profile.token):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(f"POST /v1/messages?beta=true HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {token}\r\n"
                         "Content-Length: 2\r\n\r\n{}".encode())
            await writer.drain()
            data = await reader.read()
            writer.close()
            if token == "bad":
                assert not calls
            elif probe:
                assert b"HTTP/1.1 503" in data and not calls
                return
            else:
                assert b"data: ok\n\n" in data
        assert calls[0]["path"] == "/v1/messages" and calls[0]["turn"] == profile.turn
        assert profile.token not in str(calls) and not relay.pending
    finally:
        profile.close()


@pytest.mark.integration
@pytest.mark.skipif(not os.environ.get("STUDIO_TEST_PRIVATE_CLI"),
                    reason="нужен распакованный тестовый Studio CLI")
async def test_real_private_cli_against_local_stub(agent, root, home, monkeypatch):
    """Фиктивный API через локальный вход. Установленный у человека CLI не используется."""
    exe = os.environ["STUDIO_TEST_PRIVATE_CLI"]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "personal"))
    (home / "studio-cli").mkdir()
    runner = local_runner(agent, home, Path(exe))
    queries = []
    frames = []

    def send(frame):
        if frame["t"] != "studio_api" or frame.get("cancel"):
            if frame["t"] == "ev":
                frames.append(frame["e"])
            return True
        body = json.loads(base64.b64decode(frame["body"]))
        queries.append((frame["path"], body["model"]))
        message = {"type": "message", "id": "msg_fake", "role": "assistant", "model": body["model"],
                   "content": [], "usage": {"input_tokens": 2, "output_tokens": 0}, "stop_reason": None}
        events = [{"type": "message_start", "message": message},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                  {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "PRIVATE_OK"}},
                  {"type": "content_block_stop", "index": 0},
                  {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                   "usage": {"output_tokens": 1}}, {"type": "message_stop"}]
        if body.get("stream"):
            data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        else:
            data = json.dumps({"input_tokens": 2} if frame["path"].endswith("count_tokens") else {
                **message, "content": [{"type": "text", "text": "PRIVATE_OK"}], "stop_reason": "end_turn"})
        for part in ({"status": 200, "stream": bool(body.get("stream"))},
                     {"data": base64.b64encode(data.encode()).decode()}, {"end": True}):
            agent.studio_api.receive({"id": frame["id"], **part})
        return True

    agent.send = send
    await agent.handle(req("open", pin=None))
    await agent.handle(model_frame())
    await asyncio.wait_for(runner._turns[CHAT].task, 25)
    assert ("/v1/messages", "qwen-flash-next") in queries, (queries, frames[-1:])
    assert any("PRIVATE_OK" in item.get("text", "") for item in frames)
    assert not (home / "personal").exists()
    assert list((home / "studio-cli/.claude/projects").rglob(CHAT + ".jsonl"))
def test_response_overflow_immediately_cancels_the_matching_request():
    frames = []
    relay = studio_cli.Relay(frames.append)
    queue = relay.pending["example"] = asyncio.Queue(1)
    queue.put_nowait({"status": 200})
    relay.receive({"id": "example", "data": "sample"})
    assert frames == [{"t": "studio_api", "id": "example", "cancel": True}]
    assert queue.get_nowait() is None and not relay.pending


async def test_forward_splits_binary_body_and_cancels_after_last_failed_part(monkeypatch):
    frames = []

    def send(frame):
        frames.append(frame)
        return frame.get("more")

    monkeypatch.setattr(studio_cli, "PART", 4)
    relay = studio_cli.Relay(send)
    content = bytearray(b"01234567\xff")
    with pytest.raises(OSError):
        await relay.forward("turn", "/v1/messages", "", content, None, None)
    assert [part["more"] for part in frames[:-1]] == [True, True, False]
    assert b"".join(base64.b64decode(part["body"]) for part in frames[:-1]) == content
    assert frames[-1] == {"t": "studio_api", "id": frames[0]["id"], "cancel": True}
    assert not relay.pending


def test_install_download_rejects_mismatched_hash_and_stops_before_writing(tmp_path, monkeypatch):
    from hashlib import sha256
    from io import BytesIO
    import threading

    payload = b"x" * (1024 * 1024 + 1)
    source = SimpleNamespace(open=lambda *args, **kwargs: BytesIO(payload))
    monkeypatch.setattr(studio_install.urllib.request, "build_opener", lambda *args: source)
    stop = threading.Event()
    studio_install.download("", tmp_path / "ok", sha256(payload).hexdigest(), stop)
    assert (tmp_path / "ok").read_bytes() == payload
    with pytest.raises(ValueError, match="checksum"):
        studio_install.download("", tmp_path / "wrong", "0" * 64, stop)
    stop.set()
    with pytest.raises(InterruptedError):
        studio_install.download("", tmp_path / "stopped", "0" * 64, stop)
    assert not (tmp_path / "stopped").stat().st_size
