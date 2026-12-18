"""Добровольная установка Studio CLI и Python. Состав комплекта зафиксирован выпуском моста."""
import asyncio
import hashlib
import logging
import os
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import host, limits
from .atomic import write_atomic
from .errors import Refused
from .i18n import tr

log = logging.getLogger(__name__)
PYTHON = "3.13.18"
RELEASE = "20261110"
SDK = "0.2.174"
CLI = "2.1.310"
CHECK_INTERVAL = 15 * 60
WARNINGS = {"auth": "Шлюз отклонил ключ Studio CLI", "model": "Модель не ответила на запрос Studio CLI",
            "policy": "Шлюз недоступен по правилам Студии", "changed": "Настройки модели изменились",
            "network": "Не удалось подключиться к модели через Студию"}


def describe(data):
    if data["state"] == "disconnected":
        return tr("Предупреждение") + " — " + tr("Нет связи со Студией")
    if data["state"] == "offline":
        return tr("Подключитесь к Студии для проверки доступа")
    if data["state"] == "denied":
        return tr("Нет доступа к Studio CLI")
    if data["state"] == "warning":
        return tr("Предупреждение") + " — " + tr(WARNINGS.get(data.get("warning"), WARNINGS["network"]))
    if data["state"] == "ready":
        return tr("Модель {0} · Контекст {1} токенов", data["model"], f"{data['context']:,}".replace(",", " "))
    return tr({"checking": "Проверяю связь с моделью…", "installing": "Идёт установка…", "error": "Ошибка установки",
               "available": "Не установлено", "outdated": "Требуется обновление"}[data["state"]])


# triple Python, SHA-256 архива Python, платформа wheel, путь PyPI и SHA-256 нативного wheel SDK.
PACKAGES = {
    "win32-x64": ("x86_64-pc-windows-msvc", "2e0fed09d48989f64c9305da9ff2d37a41c0d13ab2aa6283405b2b620dfbf805",
                  "win_amd64", "03/b0/d0e30318a9a48beed59f73f21341afbd50ffa24d5c2c73cd4edfff15509f",
                  "8be611533b7be210791a39716479d7d692e5e3afe8798529b5262db00f470165"),
    "darwin-arm64": ("aarch64-apple-darwin", "7a2384641584ab9984221fcb0fc9265df465922af71be71410529e2a9c3f0540",
                     "macosx_11_0_arm64", "b9/92/4fd927a4c8cd3ebbdf16b6a3d2c1932df6dd46561a8747f82f34a9636919",
                     "7729458ca2e0031e6d67452dd8fdda4ff07b4fcf40c4bfed867c78ae963bdbdd"),
    "darwin-x64": ("x86_64-apple-darwin", "d27d59a722db9f69926eb6d9564071247221f45a04da920ea7f3001c97e32f9b",
                   "macosx_11_0_x86_64", "4a/ad/c09cd2dcae60d1c3b43b1587633e22a77a637ca8ba6783cd91285a700a0b",
                   "368699227f4ccb6fff541f4add983854fdd6e95fed5e509264cb079316ae234b"),
    "linux-x64": ("x86_64-unknown-linux-gnu", "f2d2199eb25880e07863b391cf7124e7ffa1338b0d65600dfcec117c4223a7fb",
                  "manylinux_2_17_x86_64", "7c/f6/6f63561fbb79d9d2bd26219dffe1458c99b59ee5ae78bb9dac808c22d546",
                  "728592effdfe63e96fbad7ba3b2ddf642e3aad344e73692b429898fbfcb33f12"),
    "linux-arm64": ("aarch64-unknown-linux-gnu", "55c00325f7c1fddf325dfc621aabdfbbac4dc54adda224af88ec411dc12db239",
                    "manylinux_2_17_aarch64", "c4/f1/58aa5f772dd370fd764948641a4a87b1e7661adb0772d73a219276f59514",
                    "0d46be4e858418227d1d455c7787335f4bed073899f48b657c01cc210683803f"),
}


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urllib.parse.urlsplit(newurl)
        if url.scheme != "https" or url.netloc not in {limits.HOSTS[k] for k in ("github", "wheels", "releases")}:
            raise ValueError("redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, target, expected, stop):
    digest = hashlib.sha256()
    with urllib.request.build_opener(Redirect()).open(url, timeout=15) as source, target.open("xb") as output:
        while chunk := source.read(1024 * 1024):
            if stop.is_set():
                raise InterruptedError()
            if output.tell() + len(chunk) > 200 * 1024 * 1024:
                raise ValueError("size")
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("checksum")


def binaries(folder):
    base = folder / "python"
    if os.name == "nt":
        return base / "claude.exe", base / "python.exe"
    return base / "bin/claude", base / "bin/python3"


def build(stage, arch, stop):
    triple, checksum, platform, path, wheel_hash = PACKAGES[arch]
    archive, wheel = stage / "python.tar.gz", stage / "sdk.whl"
    name = f"cpython-{PYTHON}+{RELEASE}-{triple}-install_only_stripped.tar.gz"
    download(f"https://{limits.HOSTS['github']}/astral-sh/python-build-standalone/releases/download/{RELEASE}/{name}",
             archive, checksum, stop)
    download(f"https://{limits.HOSTS['wheels']}/packages/{path}/claude_agent_sdk-{SDK}-py3-none-{platform}.whl",
             wheel, wheel_hash, stop)
    with tarfile.open(archive, "r:gz") as package:
        # Извлекается только закреплённый архив после сверки SHA-256.
        package.extractall(stage, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    cli, python = binaries(stage)
    with zipfile.ZipFile(wheel) as package:
        with package.open("claude_agent_sdk/_bundled/" + cli.name) as src, cli.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    cli.chmod(0o755)
    archive.unlink()
    wheel.unlink()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("CLAUDE", "ANTHROPIC_", "PYTHON"))}
    env.update(CLAUDE_CONFIG_DIR=str(stage / ".check"), DISABLE_AUTOUPDATER="1", DISABLE_TELEMETRY="1")
    for exe, version in ((cli, CLI), (python, PYTHON)):
        if stop.is_set():
            raise InterruptedError()
        with subprocess.Popen([str(exe), "--version"], env=env, cwd=stage, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=host.NO_WINDOW) as child:
            deadline = time.monotonic() + 60
            try:
                while True:
                    if stop.is_set() or time.monotonic() >= deadline:
                        raise InterruptedError()
                    try:
                        stdout, _ = child.communicate(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.kill()
                    child.communicate()
        if child.returncode or version.encode() not in stdout.split():
            raise ValueError("version")


class Installation:
    def __init__(self, home: Path, runner, send):
        self.home = home / "studio-cli"
        self.arch = host.vscode_platform()
        self.version = f"{self.arch}-{SDK}-{PYTHON}-{RELEASE}"
        self.marker = self.home / "installed"
        self.runner, self.send = runner, send
        self.task = None
        self.stopping = threading.Event()
        self.install_requested = False
        self.info = None
        self.checks = {}
        self.state = "available"
        if self.marker.is_file():
            try:
                self.state = "outdated"
                if self.marker.read_text("ascii").strip() == self.version and self._complete():
                    self._activate()
            except (OSError, ValueError):
                self.state = "error"

    def welcome(self, info):
        self.info = info if isinstance(info, dict) and info.get("allowed") is True else None
        if self.info and self.state == "outdated" and self.arch in PACKAGES:
            self.start()

    def disconnect(self):
        self.info = None
        for future in self.checks.values():
            if not future.done():
                future.set_result(None)

    async def monitor(self, sleep=asyncio.sleep):
        if self.state == "ready" and self.info:
            await self.check()
        while True:
            await sleep(CHECK_INTERVAL)
            if self.state != "installing":
                await self.check()

    async def check(self, install=False):
        self.install_requested |= install
        if self.checks:
            return
        rid = secrets.token_hex(8)
        pending = self.checks[rid] = asyncio.get_running_loop().create_future()
        try:
            if self.send({"t": "studio_check", "id": rid, "probe": self.state == "ready"}) is False:
                return
            self.info = await asyncio.wait_for(pending, 40)
            if self.info and self.info.get("allowed") is True and (self.install_requested or self.state == "outdated" and self.arch in PACKAGES):
                self.start()
        except TimeoutError:
            self.info = {"warning": "network"} if self.state == "ready" else None
        finally:
            self.install_requested = False
            self.checks.pop(rid, None)

    def checked(self, frame):
        rid = frame.get("id")
        future = self.checks.get(rid) if isinstance(rid, str) else None
        if future and not future.done():
            info = frame.get("info")
            if not isinstance(info, dict):
                info = None
            elif "model" in info:
                if (not isinstance(info["model"], str) or not 1 <= len(info["model"]) <= 300
                        or type(info.get("context")) is not int or info["context"] <= 0):
                    info = {"warning": "network"}
            future.set_result(info)

    def _complete(self):
        return all(file.is_file() and os.access(file, os.X_OK) for file in binaries(self.home / self.version))

    def _activate(self):
        self.runner.cli_path = binaries(self.home / self.version)[0]
        self.state = "ready"

    def _install(self):
        host.private_dir(self.home, parents=True, exist_ok=True)
        target = self.home / self.version
        if not self._complete():
            with host.temporary_dir(self.home, "install-") as work:
                stage = Path(work) / "bundle"
                stage.mkdir()
                build(stage, self.arch, self.stopping)
                if self.stopping.is_set():
                    raise InterruptedError()
                if target.exists():
                    target.rename(Path(work) / "incomplete")
                stage.rename(target)
        write_atomic(self.marker, self.version.encode("ascii"))

    def start(self):
        if self.stopping.is_set():
            raise Refused("closed")
        if self.arch not in PACKAGES:
            raise Refused("unsupported", "Для этой платформы нет Studio CLI")
        if self.state not in ("ready", "installing"):
            self.state = "installing"
            self.send({"t": "studio_status", "state": self.state})
            self.task = asyncio.create_task(self._run())
        return {"state": self.state}

    async def _run(self):
        try:
            await asyncio.to_thread(self._install)
            self._activate()
        except Exception as error:
            log.warning("Studio CLI: %s", type(error).__name__)
            self.state = "error"
        self.send({"t": "studio_status", "state": self.state})
        if self.state == "ready":
            await self.check()
