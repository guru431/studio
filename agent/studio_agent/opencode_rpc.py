"""OpenCode ACP по stdio: только локальный процесс, без TCP и журналирования содержимого."""

import asyncio
import os
import subprocess
from pathlib import Path

from . import acp, host
from .acp import RPC_SEC, RpcError  # noqa: F401
from .native import core


def is_desktop(path):
    return path.name.lower() in ("opencode-cli", "opencode-cli.exe")


def find_clis() -> list[Path]:
    return core.opencode_binaries(not (host.MACOS or host.LINUX), host.MACOS)


def find_cli() -> Path | None:
    return next(iter(find_clis()), None)


def version(path: Path) -> str:
    result = subprocess.run([str(path), "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                            timeout=RPC_SEC, creationflags=host.NO_WINDOW)
    return result.stdout.decode("utf-8", "replace").strip()[:64] if result.returncode == 0 else "OpenCode"


class Client(acp.Client):
    """`opencode acp` по stdio."""

    capabilities = {**acp.Client.capabilities, "_meta": {"opencode/child-session-updates": True}}

    def __init__(self, path: Path, cwd: Path, *, spawn=asyncio.create_subprocess_exec):
        super().__init__([str(path), "acp"], cwd, spawn=spawn)
        self.path = path
