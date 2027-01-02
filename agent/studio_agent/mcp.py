"""MCP проекта: настройки владельца под DPAPI и адаптеры движков.

Конфиг не попадает в репозиторий проекта и не меняет настройки установленных CLI.
Чтение и запись вызываются из рабочего потока; имена/секреты в журнал не идут.
"""

import asyncio
import json
import os
import shutil
from pathlib import Path

from . import dpapi, host, store
from .errors import Refused
from .native import core

MAX_BYTES = 64 * 1024
MAX_SERVERS = 32
ENGINES = ("claude", "codex", "opencode", "deepseek", "antigravity", "pi")


def validate(config, engine):
    """Единый формат mcpServers и проверка ограничений движка до записи на диск."""
    return core.validate_mcp(config, engine, ENGINES, MAX_SERVERS, MAX_BYTES)


def _path(home, project, engine):
    if engine not in ENGINES:
        raise Refused("invalid")
    path = os.path.normcase(str(Path(project).resolve()))
    return Path(home) / "mcp" / core.mcp_filename(path, engine)


def load(home, project, engine):
    path = _path(home, project, engine)
    try:
        if path.stat().st_size > MAX_BYTES * 2:
            raise ValueError()
        config = json.loads(dpapi.unprotect(path.read_bytes()))
    except FileNotFoundError:
        return {"mcpServers": {}}
    except (OSError, ValueError):
        raise Refused("error", "Настройки MCP не читаются на этом компьютере") from None
    return validate(config, engine)


def save(home, project, engine, config):
    validate(config, engine)
    path = _path(home, project, engine)
    path.parent.mkdir(parents=True, exist_ok=True)
    store.write_atomic(path, dpapi.protect(json.dumps(config, ensure_ascii=True).encode("utf-8")))


def claude(config):
    return core.mcp_servers(config, "claude")


class ClaudeConfig:
    """Временный конфиг MCP живёт до завершения процесса помощника."""

    def __init__(self, home, project, engine="claude"):
        self.directory = None
        self.path = {}
        config = load(home, project, engine)
        servers = core.mcp_servers(config, engine)
        if servers:
            root = Path(home) / "mcp"
            root.mkdir(parents=True, exist_ok=True)
            self.directory = host.temporary_dir(root, "runtime-")  # Windows — ACL профиля, не DACL 0o700
            try:
                if engine == "pi":
                    path = Path(self.directory.name) / "studio-mcp.mjs"
                    entries = json.dumps(list(servers.items()), ensure_ascii=True)
                    path.write_text("export default function (pi) {\n"
                                    f"  const servers = {entries};\n"
                                    "  for (const [name, config] of servers) pi.registerMcpServer(name, config);\n"
                                    "}\n", encoding="utf-8")
                else:
                    path = Path(self.directory.name) / "config.json"
                    path.write_text(json.dumps({"mcpServers": servers}, ensure_ascii=True), encoding="utf-8")
                self.path = str(path)
            except BaseException:
                self.cleanup()
                raise

    def cleanup(self):
        if self.directory is not None:
            self.directory.cleanup()
            self.directory = None


def sweep(home) -> int:
    """При старте ядра, до первого хода: открытые конфиги (`runtime-*`) ходов, оборванных падением моста или
    выключением компьютера, — заголовки и `env` MCP иначе лежали бы открытым текстом без срока."""
    gone = 0
    try:
        stale = [p for p in (Path(home) / "mcp").glob("runtime-*") if p.is_dir() and not p.is_symlink()]
    except OSError:
        return 0
    for path in stale:
        shutil.rmtree(path, ignore_errors=True)
        gone += not path.exists()
    return gone


async def claude_config(project, *, engine="claude"):
    """Отмена не теряет файл, который ещё создаётся в рабочем потоке."""
    work = asyncio.create_task(asyncio.to_thread(lambda: ClaudeConfig(store.home(), project, engine)))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        try:
            config = await work
        except Exception:
            pass
        else:
            await asyncio.to_thread(config.cleanup)
        raise


def codex(config):
    return core.mcp_servers(config, "codex")


def opencode(config, info, *, unsupported="Эта версия OpenCode не поддерживает выбранный транспорт MCP"):
    return core.mcp_acp(config, info, False, unsupported)


def deepseek(config, info):
    return core.mcp_acp(config, info, True, "Эта версия DeepSeek Harness не поддерживает MCP по HTTP")
