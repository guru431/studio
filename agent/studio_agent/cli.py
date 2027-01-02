"""Claude Code на машине: `claude.exe` расширения VS Code, его версия, модели и усилия; окружение моста."""

import asyncio
import contextlib
import logging
import json
import os
import re
import subprocess
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions

from . import VERSION, cli_paths, host, limits
from .claude_sdk import ClaudeSDKClient
from .native import core

log = logging.getLogger(__name__)

VSCODE_EXTENSIONS = Path.home() / ".vscode" / "extensions"
VERSION_SEC = 30
VERSION_MAX = 64
PROBE_SEC = 60
DISCONNECT_SEC = 10
MODELS_MAX = 50
LABEL_MAX = 100
NO_HOOKS = json.dumps({"disableAllHooks": True})
SETTINGS = ["user", "project", "local"]
DEFAULTS: dict[str, dict] = {}
DEFAULTS_MAX = 8
# Сессия начата пользователем через Studio. VS Code исключает sdk-py/sdk-ts/sdk-cli из своего списка;
# Штатное значение local-agent обозначает локальный мост; SDK по-прежнему управляет транспортом.
ENV = {"CLAUDE_AGENT_SDK_CLIENT_APP": f"studio-agent/{VERSION}", "CLAUDE_CODE_ENTRYPOINT": "local-agent"}
SUBAGENT_LIMITS = core.SUBAGENT_LIMITS
# Привязка к сессии того, кто запустил мост (Claude Code, терминал VS Code): ходам она чужая.
SESSION_ENV = frozenset({"CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
                         "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_SSE_PORT", "CLAUDE_PID", "CLAUDE_CODE_EXECPATH",
                         "CLAUDE_PLUGIN_DATA", "CLAUDE_EFFORT", "TRACEPARENT", "CLAUDE_CODE_INVOKED_SKILLS",
                         "ELECTRON_RUN_AS_NODE", "CODEX_THREAD_ID", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE"})
SESSION_PREFIXES = ("CLAUDE_CODE_MESSAGING_", "VSCODE_", "CODEX_COMPANION_")
# git VS Code: помощники в его папке; без `VSCODE_GIT_IPC_HANDLE` (он уходит с `VSCODE_*`) они не работают.
VSCODE_GIT = frozenset({"GIT_ASKPASS", "GIT_EDITOR"})
VSCODE_MARKS = ("\\resources\\app\\extensions\\git\\", "vs code", "vscode")


def find_clis(extensions: Path | None = None) -> list[Path]:
    """`claude.exe` новейшего расширения; версии — числами (2.1.312 > 2.1.99), папка без файла пропускается."""
    pattern = re.compile(r"anthropic\.claude-code-(\d+(?:\.\d+)*)-" + host.vscode_platform())
    found = []
    name = "claude" if host.MACOS or host.LINUX else "claude.exe"
    for root in (extensions,) if extensions is not None else (VSCODE_EXTENSIONS, Path.home() / ".vscode-insiders/extensions"):
        with contextlib.suppress(OSError):
            for entry in root.iterdir():
                match = pattern.fullmatch(entry.name)
                exe = entry / "resources/native-binary" / name
                if match and exe.is_file():
                    found.append((tuple(map(int, match.group(1).split("."))), exe))
    npm = [path for root in cli_paths.npm_roots("claude") for path in cli_paths.matches(root,
        f"@anthropic-ai/claude-code/bin/{name}", f"@anthropic-ai/claude-code/vendor/*/{name}",
        f"@anthropic-ai/claude-code-*/{name}", f"@anthropic-ai/claude-code/node_modules/@anthropic-ai/claude-code-*/{name}")]
    return cli_paths.files([*(path for _, path in sorted(found, reverse=True)), *npm, *cli_paths.on_path(name),
                            Path.home() / ".local/bin" / name])


def find_cli(extensions: Path | None = None) -> Path | None:
    return next(iter(find_clis(extensions)), None)


def current(path: Path | None, find=find_cli) -> Path | None:
    """Прежний `claude.exe`, пока файл есть; иначе новейший заново (VS Code обновил расширение и удалил прежнюю
    папку — как `worker.py::_claude_bin`); нет — `None`. Блокирует — звать в потоке."""
    if path is not None and path.is_file():
        return path
    return find()


def drop_session_env(environ=os.environ) -> int:
    """Убрать из окружения моста привязку к чужой сессии (`SESSION_ENV`, `SESSION_PREFIXES`, `TERM_PROGRAM=vscode`,
    `GIT_ASKPASS`/`GIT_EDITOR` из папки VS Code); прочее окружение владельца (`ANTHROPIC_*`, настройки `CLAUDE_CODE_*`)
    не трогается. Итог — сколько убрано."""
    return core.cli_drop_session_env(environ, SESSION_ENV, SESSION_PREFIXES, VSCODE_GIT, VSCODE_MARKS)


def cli_version(path: Path | None, *args: str | Path) -> str:
    """Первое слово `<cli> --version`, пустая строка без CLI или при сбое."""
    if path is None:
        return ""
    try:
        r = subprocess.run([str(path), *map(str, args), "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                           timeout=VERSION_SEC, creationflags=host.NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return core.software_cli_version(r.stdout, VERSION_MAX) if r.returncode == 0 else ""


def models_from(info: dict | None) -> tuple[list[dict], list[str]]:
    """`models` ответа `get_server_info` → модели `{"id", "label"}` (без `default`) и усилия в порядке EFFORTS."""
    return core.cli_models(info, limits.MODEL_ID, limits.EFFORTS, MODELS_MAX, LABEL_MAX)


def _drop(_line: str) -> None:
    """stderr Claude Code — прочь: в журнал он не идёт."""


def _settings(root):
    """Настройки владельца, проекта и локальные в порядке их применения."""
    for path in [Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))) / "settings.json",
                 Path(root) / ".claude/settings.json", Path(root) / ".claude/settings.local.json"]:
        try:
            yield json.loads(path.read_text("utf-8-sig"))
        except (OSError, ValueError):
            pass


def subagent_limits(root):
    """Только лимиты запуска из окружения и штатных настроек."""
    return core.cli_subagent_limits(os.environ, _settings(root))


def coding_prompt(limits):
    """Штатный Claude Code prompt и явное планирование в пределах настроек владельца."""
    return core.cli_coding_prompt(limits)


def settings_from(info, root, context=None, *, model=None, effort=None, access=None):
    """Конкретные значения от CLI и штатное автоматическое усилие при отсутствии выбора."""
    return core.cli_settings(info, context, _settings(root), model, effort, access,
                             os.environ.get("CLAUDE_CODE_EFFORT_LEVEL"))


async def probe(root: str, cli_path: Path | None, factory=ClaudeSDKClient) -> tuple[list[dict], list[str]]:
    """Модели и усилия: короткий клиент в папке проектов (≤ 60 с); сбой — `([], [])`, в журнал — имя типа."""
    if cli_path is None:
        return [], []
    client = None

    async def ask():
        await client.connect()
        info = await client.get_server_info() or {}
        defaults = await asyncio.to_thread(settings_from, info, root)
        DEFAULTS.pop(str(root), None)
        DEFAULTS[str(root)] = defaults
        while len(DEFAULTS) > DEFAULTS_MAX:
            DEFAULTS.pop(next(iter(DEFAULTS)))
        return info

    try:
        client = factory(options=ClaudeAgentOptions(cwd=root, cli_path=cli_path, setting_sources=SETTINGS,
                                                    settings=NO_HOOKS, strict_mcp_config=True, mcp_servers={},
                                                    env=dict(ENV), stderr=_drop, extra_args={"chrome": None}))
        info = await asyncio.wait_for(ask(), PROBE_SEC)
    except Exception as e:
        log.warning("модели Claude Code: %s", type(e).__name__)
        return [], []
    finally:
        if client is not None:  # и при сбое: иначе claude.exe останется
            with contextlib.suppress(Exception):
                await asyncio.wait_for(client.disconnect(), DISCONNECT_SEC)
    return models_from(info)
