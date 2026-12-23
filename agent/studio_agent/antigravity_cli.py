"""Компонент Windows из комплекта моста. Вход Google запускает только локальное окно."""
import asyncio
import contextlib
import hashlib
import http.client
import os
import subprocess
import threading
from functools import lru_cache
from pathlib import Path

from . import host, store, updater


SIZE = 332987400
SHA256 = "b266d1b276481d97793c18dcaf5464337ad46e1fc8df0606ede894319d558119"


def environment():
    """Самообновление заменяет agy.exe, и при следующем запуске SHA-256 уже не совпадает."""
    return {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}


@lru_cache(maxsize=2)
def _matches(path, stamp):
    """Кэш только для того же файла с неизменными атрибутами."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == SHA256


def find(home: Path):
    if host.LINUX or host.MACOS:
        return None
    path = home / "antigravity-cli" / "agy.exe"
    try:
        info = path.stat()
        if info.st_size != SIZE or not path.is_file() or path.resolve() != home.resolve() / "antigravity-cli" / "agy.exe":
            return None
        if _matches(path, (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns)):
            return path
    except OSError:
        pass
    return None


def restore(home: Path, stop: threading.Event):
    """При переходе со старого ZIP получить часть комплекта по ключу устройства."""
    if host.LINUX or host.MACOS:
        return None
    key = store.load_key(home)
    if not key:
        return None
    url = updater.package_url(store.load_config(home).url) + "?platform=antigravity"
    folder = home / "antigravity-cli"
    host.private_dir(folder, exist_ok=True)
    if folder.resolve() != home.resolve() / folder.name:
        raise ValueError("directory")
    with host.temporary_dir(folder, "install-") as work:
        pending = Path(work) / "agy.exe"
        try:
            updater._download(url, key, pending, SIZE, SHA256, stop=stop)
        except http.client.HTTPException as error:
            raise OSError("download") from error
        if stop.is_set():
            raise InterruptedError()
        pending.replace(folder / pending.name)
    return find(home)


async def ensure(home: Path):
    """При отмене остановить загрузку и дождаться удаления временного файла."""
    stop = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(restore, home, stop))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        stop.set()
        await asyncio.gather(task, return_exceptions=True)
        raise


async def login(path: Path, *, interactive=False):
    """CLI ведёт вход в браузере и хранит учётные данные в профиле пользователя."""
    args = [str(path), "login"]
    if not interactive:
        args.append("--status")
    process = await asyncio.create_subprocess_exec(
        *args, cwd=str(path.parent), env=environment(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=host.NO_WINDOW)
    try:
        return await asyncio.wait_for(process.wait(), 300 if interactive else 10) == 0
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
