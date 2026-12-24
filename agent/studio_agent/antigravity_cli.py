"""Компонент Windows из комплекта моста. Вход Google запускает только локальное окно."""
import asyncio
import contextlib
import hashlib
import http.client
import os
import subprocess
import threading
from pathlib import Path

from . import host, store, updater


VERSION = "1.6.2"
SIZE = 332987400
SHA256 = "b266d1b276481d97793c18dcaf5464337ad46e1fc8df0606ede894319d558119"


def environment():
    """Самообновление заменяет agy.exe, и при следующем запуске SHA-256 уже не совпадает."""
    return {**os.environ, "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}


def find(home: Path):
    if host.LINUX or host.MACOS:
        return None
    path = home / "antigravity-cli" / "agy.exe"
    try:
        if (path.stat().st_size != SIZE or not path.is_file()
                or path.resolve() != home.resolve() / "antigravity-cli" / "agy.exe"):
            return None
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() == SHA256:
                return path
    except OSError:
        pass
    return None


def restore(home: Path, stop: threading.Event):
    """Восстановить компонент текущей версии моста по ключу устройства."""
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
