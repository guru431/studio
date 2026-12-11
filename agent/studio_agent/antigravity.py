"""Google Antigravity CLI через штатный ACP."""

import asyncio
import contextlib
import os
import re
import uuid
from pathlib import Path

from . import acp, cli_paths, host
from .errors import Refused


def find_clis():
    windows = not (host.LINUX or host.MACOS)
    name = "agy.exe" if windows else "agy"
    home = Path.home()
    local = os.environ.get("LOCALAPPDATA") if windows else None
    candidates = [*cli_paths.on_path(name), home / ".gemini" / "bin" / name, home / ".local" / "bin" / name]
    if local:
        candidates.append(Path(local) / "agy" / "bin" / name)
    return cli_paths.files(candidates)


def find_cli():
    return next(iter(find_clis()), None)


class AntigravityRunner(acp.AcpRunner):
    ENGINE, LABEL = "antigravity", "Antigravity"
    SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
    EFFORT_KEY = "thought_level"
    ALIASES_FILE, CHOICES_DIR = "antigravity-chats.json", "antigravity"
    NAMESPACE = uuid.UUID("21e49b93-7bd4-48da-aec2-d732c234aaf3")
    FAILED = "Не удалось выполнить ход Antigravity"
    UNAVAILABLE = "Настройка недоступна в Antigravity"

    def __init__(self, emit, *, home, find_cli=find_cli, factory=acp.Client):
        super().__init__(emit, home=home, find_cli=find_cli, factory=factory)
        self.unavailable = None

    @property
    def unavailable_message(self):
        return self.unavailable

    async def subscription_usage(self, root, now):
        from . import antigravity_usage

        return await asyncio.to_thread(lambda: antigravity_usage.read(self.find_acp(), root, now))

    def _session_project(self, row, project):
        cwd = row.get("cwd")
        # ACP Antigravity encodes the Windows drive as /C:/… in session/list.
        if Path(project).drive and isinstance(cwd, str) and re.match(r"^/[A-Za-z]:/", cwd):
            row = {**row, "cwd": cwd[1:]}
        return super()._session_project(row, project)

    async def _connect(self, project, *, access=None):
        path = await asyncio.to_thread(self.find_acp)
        if path is None:
            self.unavailable = "Установите Antigravity CLI (agy) на этом компьютере"
            raise Refused("unsupported", self.unavailable)
        self.unavailable = None
        rpc = self.rpc_factory([path, "acp", "--disable-telemetry"], project)
        await rpc.connect()
        return rpc

    async def _session(self, rpc, method, params, **kwargs):
        try:
            return await rpc.request(method, params, **kwargs)
        except acp.RpcError as error:
            if error.auth:
                self.unavailable = "Войдите в Antigravity CLI на этом компьютере (agy acp --login)"
                raise Refused("unsupported", self.unavailable) from None
            if error.not_found:
                raise Refused("not_found") from None
            raise

    async def _new(self, rpc, project, directories=None):
        return await self._session(rpc, "session/new", {"cwd": str(project), "mcpServers": []})

    async def _open(self, rpc, project, target, directories=None):
        return await self._session(rpc, "session/load", {"sessionId": target, "cwd": str(project), "mcpServers": []})

    async def _discard(self, rpc, target):
        await rpc.request("session/close", {"sessionId": target})

    async def _history_items(self, project, target, row, *, image_blocks=None):
        rpc = await self._connect(project)
        try:
            await self._open(rpc, project, target)
            return acp.normalize(self._updates(rpc, target), image_blocks=image_blocks)
        finally:
            with contextlib.suppress(OSError):
                await rpc.disconnect()
