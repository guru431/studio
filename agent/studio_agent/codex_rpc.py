"""Локальный Codex app-server по JSONL/stdio: без TCP и без записи stderr в журнал."""

import asyncio
import contextlib
import functools
import json
import os
import platform
import subprocess
import time
from pathlib import Path

from . import VERSION, chrome, cli_paths, host, jobs, limits
from .native import core

RPC_SEC = 25
STORE_CLI_TTL = 300  # Поиск MSIX запускает PowerShell, остальные установки проверяются сразу.
# Строка stdout app-server: ответ `thread/read` с `includeTurns` — вся история одной строкой, картинки —
# base64 `data:` URL. Предел кадра канала (48 МиБ) к ней не относится; длиннее LINE_MAX — отказ одному запросу.
LINE_MAX = 256 * limits.MIB
CHUNK = limits.MIB


@functools.lru_cache(maxsize=1)
def _store_cli(bucket):
    system = Path(os.environ.get("SystemRoot", ""))
    exe = system / "System32/WindowsPowerShell/v1.0/powershell.exe"
    if not exe.is_absolute() or not exe.is_file():
        return []
    try:
        result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
            "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=4, creationflags=host.NO_WINDOW)
        if result.returncode == 0:
            return cli_paths.files(Path(line.strip()) / "app/resources/codex.exe"
                                   for line in result.stdout.decode("utf-8-sig", "replace").splitlines())
    except (OSError, subprocess.SubprocessError):
        pass
    return []


is_desktop = core.codex_desktop
_extension_version = core.codex_extension_version


def find_clis() -> list[Path]:
    """Desktop → расширение VS Code → npm → остальные установки → устаревшая копия MSIX."""
    windows = not (host.MACOS or host.LINUX)
    store = _store_cli(int(time.monotonic() // STORE_CLI_TTL)) if windows else []
    return core.codex_binaries(windows, host.MACOS, host.vscode_platform(), platform.machine(), store)


@functools.lru_cache(maxsize=32)
def _desktop_version(path, stamp):
    # Исключение не попадёт в кэш: при следующем поиске проверим Desktop снова.
    result = subprocess.run([str(path), "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                            timeout=4, creationflags=host.NO_WINDOW, check=True)
    return result.stdout.strip()


def usable(path):
    try:
        return not is_desktop(path) or bool(_desktop_version(path, path.stat().st_mtime_ns))
    except (OSError, subprocess.SubprocessError):
        return False


def find_cli() -> Path | None:
    return next((path for path in find_clis() if usable(path)), None)


def version(path: Path) -> str:
    result = subprocess.run([str(path), "--version"], capture_output=True, stdin=subprocess.DEVNULL,
                            timeout=RPC_SEC, creationflags=host.NO_WINDOW)
    return result.stdout.decode("utf-8", "replace").strip()[:64] if result.returncode == 0 else "Codex"


class RpcError(Exception):
    """Тело ошибки может содержать пути и тексты: его нельзя писать в журнал.

    `transport` — канал с app-server оборвался (EOF, не JSON); без него — ответ живого сервера.
    `too_large` — ответ длиннее `LINE_MAX`: пропущен, канал и прочие запросы живут."""

    def __init__(self, *, not_found=False, writer_active=False, method=None, code=None, transport=False,
                 too_large=False):
        super().__init__()
        self.not_found = not_found
        self.writer_active = writer_active
        self.method = method
        self.code = code if type(code) is int else None
        self.transport = transport
        self.too_large = too_large


_Oversize = core.CodexOversize


async def lines(stream):
    """Строки потока без предела `readline`: чтение кусками, строка длиннее `LINE_MAX` — `_Oversize`
    (её середина не копится в памяти). Последняя строка без перевода — как у `readline` при EOF."""
    decoder = core.CodexLines(LINE_MAX)
    while chunk := await stream.read(CHUNK):
        for line in decoder.feed(chunk):
            yield line
    if (last := decoder.finish()) is not None:
        yield last


class Client:
    def __init__(self, path: Path, cwd: Path, *, spawn=asyncio.create_subprocess_exec):
        self.path, self.cwd, self.spawn = path, cwd, spawn
        self.process = None
        self.reader = None
        self.job = None
        self.pending = {}
        self.methods = {}
        self.inbox = asyncio.Queue()
        self.seq = 0

    async def connect(self):
        env = {k: v for k, v in os.environ.items() if k not in
               {"CODEX_THREAD_ID", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE"}}
        overrides = await asyncio.to_thread(chrome.overrides, self.cwd)
        self.process = await self.spawn(str(self.path), "app-server", "--listen", "stdio://", *overrides, cwd=str(self.cwd),
                                        env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                        stderr=asyncio.subprocess.DEVNULL, limit=limits.FRAME_MAX,
                                        creationflags=host.NO_WINDOW, **host.process_group())
        # MCP-серверы и шеллы CLI — в его job: disconnect не оставит их сиротами.
        self.job = jobs.attach(getattr(self.process, "pid", None))
        self.reader = asyncio.create_task(self._read())
        try:
            await self.request("initialize", {"clientInfo": {"name": "studio_agent", "title": "Studio Agent",
                                                             "version": VERSION}})
            await self.send({"method": "initialized", "params": {}})
        except BaseException:
            await self.disconnect()
            raise

    async def send(self, frame):
        self.process.stdin.write((json.dumps(frame, ensure_ascii=True, allow_nan=False) + "\n").encode())
        await self.process.stdin.drain()

    async def request(self, method, params):
        self.seq += 1
        rid = self.seq
        future = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        self.methods[rid] = method
        try:
            frame = (json.dumps({"id": rid, "method": method, "params": params}, ensure_ascii=True, allow_nan=False)
                     + "\n").encode()
            self.process.stdin.write(frame)
            try:
                await self.process.stdin.drain()
                return await asyncio.wait_for(future, RPC_SEC)
            except (OSError, TimeoutError) as exc:
                raise RpcError(method=method, transport=True) from exc
        finally:
            self.pending.pop(rid, None)
            self.methods.pop(rid, None)
            if future.done() and not future.cancelled():
                future.exception()

    async def _read(self):
        try:
            async for line in lines(self.process.stdout):
                if isinstance(line, _Oversize):
                    # Отказ — только ожидающему этого ответа; id не найден — запрос дождётся своего срока.
                    rid = line.rid()
                    if (future := self.pending.get(rid)) is not None and not future.done():
                        future.set_exception(RpcError(method=self.methods.get(rid), too_large=True))
                    continue
                try:
                    frame = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(frame, dict):
                    continue
                core.rpc_dispatch(self, frame, RpcError, True)
        except (ValueError, OSError, RpcError):
            pass
        finally:
            core.rpc_eof(self, RpcError)

    async def disconnect(self):
        if self.process is not None:
            if self.process.stdin is not None:
                self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
                await self.process.wait()
        if self.job is not None:
            self.job.close()  # оставшиеся потомки CLI завершаются вместе с job
            self.job = None
        if self.reader is not None:
            self.reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.reader
        self.process = self.reader = None
