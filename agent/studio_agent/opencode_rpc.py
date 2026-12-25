"""OpenCode ACP по stdio: только локальный процесс, без TCP и журналирования содержимого."""

import asyncio
import os
import subprocess
from pathlib import Path

from . import acp, cli_paths, host
from .acp import RPC_SEC, RpcError  # noqa: F401


def is_desktop(path):
    return path.name.lower() in ("opencode-cli", "opencode-cli.exe")


def find_clis() -> list[Path]:
    desktop = []
    windows = not (host.MACOS or host.LINUX)
    name = "opencode.exe" if windows else "opencode"
    if host.MACOS:
        desktop = [root / "OpenCode.app/Contents/Resources/opencode-cli"
                   for root in (Path.home() / "Applications", Path("/Applications"))]
    elif windows:
        for root in (Path(os.environ.get("LOCALAPPDATA", "")), Path(os.environ.get("ProgramFiles", ""))):
            desktop.extend(cli_paths.matches(root, "Programs/OpenCode*/resources/opencode-cli.exe",
                                             "OpenCode*/resources/opencode-cli.exe", "OpenCode*/opencode-cli.exe"))
        desktop.extend(cli_paths.matches(Path(os.environ.get("APPDATA", "")),
                                         "ai.opencode.desktop/cli/*/opencode-cli.exe"))
    else:
        desktop = cli_paths.matches(Path.home() / ".local/share", "ai.opencode.desktop/cli/*/opencode-cli")
        desktop.extend(cli_paths.matches(Path("/usr/lib"), "opencode*/resources/opencode-cli", "opencode*/opencode-cli"))
    npm = [path for root in cli_paths.npm_roots("opencode") for path in cli_paths.matches(root,
        f"@opencode/cli/bin/{name}", f"@opencode-ai/cli/bin/{name}", f"opencode-*/bin/{name}",
        f"opencode-ai/node_modules/opencode-*/bin/{name}", f"@opencode/cli/node_modules/@opencode/*/bin/{name}")]
    candidates = [*desktop, *npm, *cli_paths.on_path(name), Path.home() / ".opencode/bin" / name]
    return cli_paths.files(path for path in candidates if windows or os.access(path, os.X_OK))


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
