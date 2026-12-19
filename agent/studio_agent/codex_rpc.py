"""Локальный Codex app-server по JSONL/stdio: без TCP и без записи stderr в журнал."""

import asyncio
import contextlib
import functools
import json
import os
import platform
import re
import subprocess
import time
from pathlib import Path

from . import VERSION, chrome, cli_paths, host, jobs, limits

RPC_SEC = 25
STORE_CLI_TTL = 300  # Поиск MSIX запускает PowerShell, остальные установки проверяются сразу.
# Строка stdout app-server: ответ `thread/read` с `includeTurns` — вся история одной строкой, картинки —
# base64 `data:` URL. Предел кадра канала (48 МиБ) к ней не относится; длиннее LINE_MAX — отказ одному запросу.
LINE_MAX = 256 * limits.MIB
CHUNK = limits.MIB
_EDGE = 128  # байт начала и конца переполненной строки: по ним — id ответа
_HEAD_ID = re.compile(rb'\s*\{\s*(?:"jsonrpc"\s*:\s*"2\.0"\s*,\s*)?"id"\s*:\s*(-?\d+)\s*,\s*"(?:result|error)"')
_TAIL_ID = re.compile(rb',\s*"id"\s*:\s*(-?\d+)\s*\}\s*$')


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


def is_desktop(path):
    parts = str(path).lower().replace("\\", "/")
    if "/programs/openai/codex/bin/" in parts:
        return False
    return any(marker in parts for marker in ("/openai.codex_", "/openai/codex/bin/",
                                               "/codex.app/contents/resources/"))


def _extension_version(path):
    match = re.match(r"openai\.chatgpt-(\d+(?:\.\d+)*)", path.parents[2].name)
    return tuple(map(int, match[1].split("."))) if match else ()


def find_clis() -> list[Path]:
    """Desktop → расширение VS Code → npm → остальные установки → устаревшая копия MSIX."""
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    windows = not (host.MACOS or host.LINUX)
    name = "codex.exe" if windows else "codex"
    path_clis = cli_paths.on_path(name)
    desktop = [path for path in path_clis if is_desktop(path)]
    os_name, _, arch = host.vscode_platform().partition("-")
    arch = {"arm64": "aarch64", "x64": "x86_64"}.get(arch, arch)
    targets = [(f"{os_name}-{arch}", f"{arch}-{'pc-windows-msvc' if windows else 'apple-darwin' if host.MACOS else 'unknown-linux-musl'}")]
    legacy_msix = None
    if windows:
        targets = [("windows-x86_64", "x86_64-pc-windows-msvc")]
        if platform.machine().lower() in ("arm64", "aarch64"):
            targets.insert(0, ("windows-arm64", "aarch64-pc-windows-msvc"))
        desktop.extend(_store_cli(int(time.monotonic() // STORE_CLI_TTL)))
        msix_cache = "Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local"
        legacy_msix = local / msix_cache / f"OpenAI/Codex/bin/{name}"
        desktop.extend(cli_paths.matches(local, *(f"{root}/OpenAI/Codex/bin/{layout}{name}"
            for root in (".", msix_cache)
            for layout in ("", "[0-9a-f]*/"))))  # без .staging-*
    elif host.MACOS:
        desktop.extend(root / f"Codex.app/Contents/Resources/{binary}"
                       for root in (home / "Applications", Path("/Applications"))
                       for binary in ("codex", "codex-cli"))

    extensions = [path for platform_id, _ in targets for path in sorted(cli_paths.matches(home, *(
        f"{root}/extensions/openai.chatgpt-*/bin/{platform_id}/{name}" for root in (".vscode", ".vscode-insiders"))),
        key=_extension_version, reverse=True)]
    packages = ("@openai/codex*/vendor", "@openai/codex/node_modules/@openai/codex-*/vendor")
    npm = []
    for root in cli_paths.npm_roots("codex"):
        for _, target in targets:
            npm.extend(cli_paths.matches(root, *(f"{package}/{target}/bin/{name}" for package in packages)))
        npm.extend(cli_paths.matches(root, *(f"{package}/*/codex/{name}" for package in packages)))
    current = Path(os.environ.get("CODEX_HOME") or home / ".codex") / "packages/standalone/current"
    standalone = [Path(os.environ.get("CODEX_INSTALL_DIR", "")) / name, current / "bin" / name, current / name]
    if windows:
        standalone += [local / "Programs/OpenAI/Codex/bin/codex.exe", local / "Microsoft/WinGet/Links/codex.exe",
                       Path(os.environ.get("ProgramFiles", "")) / "WinGet/Links/codex.exe"]
    candidates = cli_paths.files([*desktop, *extensions, *npm, *path_clis, *standalone])
    # Старый бинарник в кэше запускается, но может отвергнуть актуальную конфигурацию Codex.
    return sorted(candidates, key=lambda path: path == legacy_msix)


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
                if "method" in frame:
                    self.inbox.put_nowait(frame)
                elif type(frame.get("id")) is int and (future := self.pending.get(frame["id"])) is not None and not future.done():
                    if "error" in frame:
                        error = frame["error"] if isinstance(frame["error"], dict) else {}
                        message = str(error.get("message", "")).lower()
                        future.set_exception(RpcError(not_found="thread not found" in message
                                                       or "thread not loaded" in message
                                                       or "no rollout found" in message,
                            writer_active="already has an active writer" in message,
                            method=self.methods.get(frame["id"]), code=error.get("code")))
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
