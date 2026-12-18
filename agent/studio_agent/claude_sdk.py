"""Штатный клиент Claude SDK со скрытым запуском Windows-процессов транспорта."""

import os
import subprocess

import anyio
from claude_agent_sdk import CLINotFoundError
from claude_agent_sdk import ClaudeSDKClient as _SDKClient
from claude_agent_sdk._internal import session_mutations, sessions as sdk_sessions
from claude_agent_sdk._internal.transport import subprocess_cli

from .studio_cli import CURRENT


class _TransportAnyIO:
    """Локальный адаптер модуля транспорта; сам `anyio.open_process` не меняется.

    SDK 0.2.174 запускает через него и `claude -v`, и основной процесс. Остальные
    операции остаются штатными, включая отмену, потоки, окружение и очистку CLI.
    """

    def __getattr__(self, name):
        return getattr(anyio, name)

    async def open_process(self, *args, **kwargs):
        if os.name == "nt":
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        if profile := CURRENT.get():
            kwargs["env"] = profile.environment(kwargs.get("env") or os.environ)
        return await anyio.open_process(*args, **kwargs)


class _WindowsSubprocess:
    """Скрытый Git при поиске сессий и worktree; общий subprocess не меняется."""

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def run(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
        return subprocess.run(*args, **kwargs)


class ClaudeSDKClient(_SDKClient):
    """`query(..., uuid=)` — ввод со своим uuid: CLI с `--replay-user-messages` повторяет его в потоке, когда ввод
    принят в работу, в том числе поглощённый идущим ответом без отдельного `ResultMessage`."""

    async def connect(self, prompt=None) -> None:
        if self.options.cli_path is None and self._custom_transport is None:
            raise CLINotFoundError("Установите Claude Code на компьютере")
        await super().connect(prompt)

    async def query(self, prompt, session_id: str = "default", *, uuid: str | None = None) -> None:
        if uuid is None:
            return await super().query(prompt, session_id)

        async def stamped():
            if isinstance(prompt, str):
                yield {"type": "user", "message": {"role": "user", "content": prompt}, "parent_tool_use_id": None,
                       "uuid": uuid}
                return
            async for message in prompt:
                yield {**message, "uuid": uuid}  # свой uuid сильнее любого в сообщении: по нему ждём повтор

        await super().query(stamped(), session_id)


_personal_home = sdk_sessions._get_claude_config_home_dir


def _session_home():
    # В SDK 0.2.174 функции чтения, ветвления и изменения сессий обращаются сюда без options.env.
    profile = CURRENT.get()
    return profile.path if profile else _personal_home()


sdk_sessions._get_claude_config_home_dir = _session_home
# Каждый worktree в Studio имеет свой проект. SDK не должен искать сессию за его пределами.
def _no_other_worktrees(_cwd):
    return []


sdk_sessions._get_worktree_paths = _no_other_worktrees
session_mutations._get_worktree_paths = _no_other_worktrees
subprocess_cli.anyio = _TransportAnyIO()
if os.name == "nt":
    sdk_sessions.subprocess = _WindowsSubprocess()
