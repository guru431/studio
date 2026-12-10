"""Запуск SDK из GUI скрывает обе консоли, сохраняя штатный транспорт Claude."""

import json
import subprocess

import anyio
import pytest
from claude_agent_sdk import ClaudeAgentOptions, CLIConnectionError, CLINotFoundError
from claude_agent_sdk._internal.transport import subprocess_cli
from claude_agent_sdk._internal import sessions as sdk_sessions

from studio_agent import cli, limits  # cli подключает адаптер также при чтении каталога моделей
from studio_agent.turns import options_for


def test_sdk_session_git_is_hidden_without_changing_global_subprocess(monkeypatch, tmp_path):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, f"worktree {tmp_path}\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert sdk_sessions._get_worktree_paths(str(tmp_path)) == [str(tmp_path)]
    command, kwargs = calls[0]
    assert command == ["git", "worktree", "list", "--porcelain"]
    assert kwargs["cwd"] == str(tmp_path) and kwargs["timeout"] == 5
    assert kwargs["capture_output"] and kwargs["text"] and not kwargs["check"]
    assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert sdk_sessions.subprocess.SubprocessError is subprocess.SubprocessError
    subprocess.run(["unrelated.exe"])
    assert calls[-1][1] == {}


def test_turn_keeps_cli_prompt_and_merged_subagent_limits_without_overwriting_settings(monkeypatch, tmp_path):
    import json

    config = tmp_path / "config"
    project = tmp_path / "project"
    config.mkdir()
    (project / ".claude").mkdir(parents=True)
    user = config / "settings.json"
    local = project / ".claude/settings.local.json"
    user.write_text(json.dumps({"env": {cli.SUBAGENT_LIMITS[0]: "4", cli.SUBAGENT_LIMITS[1]: "1",
                                        "PRIVATE_TOKEN": "never-copy"}, "hooks": {"PreToolUse": [{"hooks": []}]}}), encoding="utf-8")
    local.write_text(json.dumps({"env": {cli.SUBAGENT_LIMITS[0]: "2"}}), encoding="utf-8")
    before = {p: p.read_bytes() for p in (user, local)}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv(cli.SUBAGENT_LIMITS[0], "9")
    options = options_for(project, tmp_path / "claude.exe", "chat", True, None, None, lambda *a: None)
    assert options.env == {**cli.ENV, cli.SUBAGENT_LIMITS[0]: "2", cli.SUBAGENT_LIMITS[1]: "1",
                           "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1"}
    assert options.system_prompt["preset"] == "claude_code"
    assert "at most 2 subagents" in options.system_prompt["append"]
    assert "spawn depth is 1" in options.system_prompt["append"]
    command = subprocess_cli.SubprocessCLITransport(prompt="", options=options)._build_command()
    assert "--system-prompt" not in command
    assert command[command.index("--append-system-prompt") + 1] == options.system_prompt["append"]
    assert "--setting-sources=user,project,local" in command
    assert options.hooks["PreToolUse"][0].hooks
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("value", ["", "0", "-1", "1.5", "4; ignored", 4, None])
def test_subagent_limit_configuration_rejects_invalid_values(monkeypatch, tmp_path, value):
    import json

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    for name in cli.SUBAGENT_LIMITS:
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "settings.json").write_text(json.dumps({"env": {cli.SUBAGENT_LIMITS[0]: value}}), encoding="utf-8")
    assert cli.subagent_limits(tmp_path) == {}


@pytest.mark.parametrize("skip_version", [False, True])
async def test_sdk_hides_version_and_turn_without_changing_global_anyio(monkeypatch, tmp_path, skip_version):
    calls = []
    stopped = []

    class Output:
        async def receive(self):
            return b"2.1.312 (Claude Code)\n"

    class Version:
        stdout = Output()

        def terminate(self):
            stopped.append(True)

        async def wait(self):
            return 0

    async def spawn(command, **kwargs):
        calls.append((command, kwargs))
        if "-v" in command:
            return Version()
        raise OSError("fixture")

    monkeypatch.setattr(anyio, "open_process", spawn)
    monkeypatch.delenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", raising=False)
    if skip_version:
        monkeypatch.setenv("CLAUDE_AGENT_SDK_SKIP_VERSION_CHECK", "1")
    options = ClaudeAgentOptions(cli_path=tmp_path / "claude.exe", cwd=tmp_path,
                                 env={"STUDIO_TEST": "kept"}, stderr=cli._drop)
    transport = subprocess_cli.SubprocessCLITransport(prompt="", options=options)
    with pytest.raises(CLIConnectionError):
        await transport.connect()
    assert len(calls) == (1 if skip_version else 2)
    assert stopped == ([] if skip_version else [True])
    assert all(kw.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW for _, kw in calls)
    command, kwargs = calls[-1]
    assert command[0] == str(options.cli_path)
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.PIPE
    assert kwargs["cwd"] == str(tmp_path) and kwargs["env"]["STUDIO_TEST"] == "kept"
    assert kwargs["env"]["CLAUDE_CODE_ENTRYPOINT"] == "sdk-py"
    # Посторонние процессы AnyIO не получают флаг транспорта Claude.
    assert anyio.open_process is spawn
    with pytest.raises(OSError):
        await anyio.open_process(["unrelated.exe"])
    assert "creationflags" not in calls[-1][1]


async def test_connect_requires_a_separately_discovered_cli(monkeypatch):
    from studio_agent.claude_sdk import ClaudeSDKClient

    def forbidden(*args, **kwargs):
        pytest.fail("SDK attempted to discover its own executable")

    monkeypatch.setattr(subprocess_cli.SubprocessCLITransport, "_find_cli", forbidden)
    with pytest.raises(CLINotFoundError):
        await ClaudeSDKClient(options=ClaudeAgentOptions()).connect()


async def test_query_stamps_its_own_uuid_over_one_already_in_the_message():
    """Повтор ввода ищется по своему uuid: чужой uuid в сообщении (картинки) заменяется, текст получает свой."""
    from studio_agent.claude_sdk import ClaudeSDKClient

    client = ClaudeSDKClient(options=ClaudeAgentOptions())
    written = []

    class Transport:
        async def write(self, data):
            written.append(json.loads(data))

    client._transport, client._query = Transport(), object()

    async def blocks():
        yield {"type": "user", "uuid": "foreign", "message": {"role": "user", "content": []}, "parent_tool_use_id": None}

    await client.query(blocks(), uuid="mine")
    await client.query("Текст", uuid="text")
    await client.query("Без uuid")
    assert [m.get("uuid") for m in written] == ["mine", "text", None]
    assert written[1]["message"] == {"role": "user", "content": "Текст"}
    assert written[2]["message"]["content"] == "Без uuid"


async def test_turn_transport_accepts_a_large_read_result(tmp_path):
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 650_000}}
    frame = {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_read", "content": [image]}]},
        "tool_use_result": {"file": {"base64": image["source"]["data"]}}}
    wire = json.dumps(frame) + "\n"
    assert len(wire) > limits.MIB

    async def stdout():
        for offset in range(0, len(wire), 65_536):
            yield wire[offset:offset + 65_536]

    class Process:
        async def wait(self):
            return 0

    options = options_for(tmp_path, tmp_path / "claude.exe", "chat", True, None, None, None)
    transport = subprocess_cli.SubprocessCLITransport(prompt="", options=options)
    transport._stdout_stream = stdout()
    transport._process = Process()
    assert [message async for message in transport.read_messages()] == [frame]
    assert options.max_buffer_size >= limits.FRAME_MAX
