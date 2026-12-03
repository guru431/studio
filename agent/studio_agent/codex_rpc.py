"""Локальный Codex app-server по JSONL/stdio: без TCP и без записи stderr в журнал."""

import asyncio
import contextlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
from pathlib import Path

from . import VERSION, chrome, host, jobs, limits

RPC_SEC = 25
# Строка stdout app-server: ответ `thread/read` с `includeTurns` — вся история одной строкой, картинки —
# base64 `data:` URL. Предел кадра канала (48 МиБ) к ней не относится; длиннее LINE_MAX — отказ одному запросу.
LINE_MAX = 256 * limits.MIB
CHUNK = limits.MIB
_EDGE = 128  # байт начала и конца переполненной строки: по ним — id ответа
_HEAD_ID = re.compile(rb'\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"id"\s*:\s*(-?\d+)\s*,\s*"(?:result|error)"')
_TAIL_ID = re.compile(rb',\s*"id"\s*:\s*(-?\d+)\s*\}\s*$')


def _newest_exe(root: Path, *patterns: str) -> Path | None:
    if not root.is_absolute():
        return None
    found = []
    for pattern in patterns:
        for path in root.glob(pattern):
            try:
                info = path.stat()
            except OSError:
                continue  # Установка могла заменить файл во время поиска.
            if stat.S_ISREG(info.st_mode):
                found.append((info.st_mtime_ns, path))
    return max(found)[1] if found else None


def _windows_cli() -> Path | None:
    if exe := shutil.which("codex.exe"):
        path = Path(exe)
        if path.is_absolute() and path.name.lower() == "codex.exe":
            return path

    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming = Path(os.environ.get("APPDATA", ""))
    wrapper = shutil.which("codex.cmd")
    npm_prefixes = (Path(wrapper).parent if wrapper else Path(),
                    Path(os.environ.get("NPM_CONFIG_PREFIX", "")), roaming / "npm")
    platforms = [("x86_64", "x86_64-pc-windows-msvc")]
    if platform.machine().lower() in ("arm64", "aarch64"):
        platforms.insert(0, ("arm64", "aarch64-pc-windows-msvc"))
    # npm может вложить платформенный пакет или поднять его рядом с @openai/codex.
    npm_packages = ("codex*/vendor", "codex/node_modules/@openai/codex-*/vendor")
    for prefix in dict.fromkeys(npm_prefixes):
        scope = prefix / "node_modules/@openai"
        for _, target in platforms:
            if path := _newest_exe(scope, *(f"{package}/{target}/bin/codex.exe" for package in npm_packages)):
                return path
        if path := _newest_exe(scope, *(f"{package}/*/codex/codex.exe" for package in npm_packages)):
            return path

    codex_home = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    if path := _newest_exe(Path(os.environ.get("CODEX_INSTALL_DIR", "")), "codex.exe"):
        return path
    if path := _newest_exe(codex_home / "packages/standalone/current", "bin/codex.exe", "codex.exe"):
        return path
    if path := _newest_exe(local, "Programs/OpenAI/Codex/bin/codex.exe", "Microsoft/WinGet/Links/codex.exe"):
        return path
    if path := _newest_exe(Path(os.environ.get("ProgramFiles", "")), "WinGet/Links/codex.exe"):
        return path

    for arch, _ in platforms:
        if path := _newest_exe(home, *(f"{root}/extensions/openai.chatgpt-*/bin/windows-{arch}/codex.exe"
                                       for root in (".vscode", ".vscode-insiders"))):
            return path

    # Store перемещает запускаемые файлы в профиль. Пропускаем каталоги .staging-*.
    desktop = "OpenAI/Codex/bin"
    msix_cache = "Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local"
    return _newest_exe(local, *(f"{root}/{layout}codex.exe"
                                for root in (desktop, f"{msix_cache}/{desktop}")
                                for layout in ("", "[0-9a-f]*/")))


def find_cli() -> Path | None:
    """Нативный CLI; оболочки cmd/ps1 не запускаются."""
    if host.MACOS or host.LINUX:
        if path := host.find_tool("codex"):
            return path
        os_name, _, arch = host.vscode_platform().partition("-")
        platform = os_name + "-" + {"arm64": "aarch64", "x64": "x86_64"}.get(arch, arch)
        found = sorted((Path.home() / ".vscode/extensions").glob(f"openai.chatgpt-*/bin/{platform}/codex"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        return found[0] if found else None
    return _windows_cli()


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


class _Oversize:
    """Строка длиннее `LINE_MAX`: от неё остаются только начало и конец."""

    def __init__(self, head, tail):
        self.head, self.tail = head, tail

    def rid(self):
        match = _HEAD_ID.match(self.head) or _TAIL_ID.search(self.tail)
        return int(match.group(1)) if match else None


async def lines(stream):
    """Строки потока без предела `readline`: чтение кусками, строка длиннее `LINE_MAX` — `_Oversize`
    (её середина не копится в памяти). Последняя строка без перевода — как у `readline` при EOF."""
    line, head, tail = bytearray(), None, b""
    while chunk := await stream.read(CHUNK):
        start = 0
        while True:
            end = chunk.find(b"\n", start)
            piece = chunk[start:] if end < 0 else chunk[start:end]
            if head is None:
                line += piece
                if len(line) > LINE_MAX:
                    head, tail, line = bytes(line[:_EDGE]), bytes(line[-_EDGE:]), bytearray()
            else:
                tail = (tail + piece)[-_EDGE:]
            if end < 0:
                break
            yield line if head is None else _Oversize(head, tail)
            line, head, tail = bytearray(), None, b""
            start = end + 1
    if head is not None:
        yield _Oversize(head, tail)
    elif line:
        yield line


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
            await self.send({"id": rid, "method": method, "params": params})
            return await asyncio.wait_for(future, RPC_SEC)
        finally:
            self.pending.pop(rid, None)
            self.methods.pop(rid, None)

    async def _read(self):
        try:
            async for line in lines(self.process.stdout):
                if isinstance(line, _Oversize):
                    # Отказ — только ожидающему этого ответа; id не найден — запрос дождётся своего срока.
                    rid = line.rid()
                    if (future := self.pending.get(rid)) is not None and not future.done():
                        future.set_exception(RpcError(method=self.methods.get(rid), too_large=True))
                    continue
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    raise RpcError()
                if "method" in frame:
                    self.inbox.put_nowait(frame)
                elif (future := self.pending.get(frame.get("id"))) is not None and not future.done():
                    if "error" in frame:
                        message = str((frame.get("error") or {}).get("message", "")).lower()
                        future.set_exception(RpcError(not_found="thread not found" in message
                                                       or "thread not loaded" in message
                                                       or "no rollout found" in message,
                            writer_active="already has an active writer" in message,
                            method=self.methods.get(frame.get("id")), code=(frame.get("error") or {}).get("code")))
                    else:
                        future.set_result(frame.get("result", {}))
        except (ValueError, OSError, RpcError):
            pass
        finally:
            for rid, future in list(self.pending.items()):
                if not future.done():
                    future.set_exception(RpcError(method=self.methods.get(rid), transport=True))
            self.inbox.put_nowait(None)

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
