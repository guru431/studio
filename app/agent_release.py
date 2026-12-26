"""Версия и контрольная сумма именно того ZIP, который публикует выкладка."""
import functools
import json
import os
import re
import zipfile
from pathlib import Path

from studio_native import core

VERSION = re.compile(r'[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}')
MAX_PACKAGE = 16 * 1024 * 1024
APK = Path(os.environ["STUDIO_ANDROID_APK"]) if os.environ.get("STUDIO_ANDROID_APK") else (
    Path(__file__).resolve().parent.parent / "agent" / "studio-agent-android.apk"
)


@functools.lru_cache(maxsize=2)
def _android(path, apk_stamp, manifest_stamp, size):
    manifest = path.with_suffix(".json")
    if not 0 < size <= 128 << 20 or manifest.stat().st_size > 2048:
        return None
    data = json.loads(manifest.read_text("utf-8"))
    if not core.android_manifest(data, size):
        return None
    with path.open("rb") as source:
        if core.file_sha256(iter(lambda: source.read(256 << 10), b"")) != data["sha256"]:
            return None
    return data


def android_package():
    """Закрепить путь к проверенной версии на время выдачи пакета."""
    try:
        path = APK.resolve(strict=True)
        stat = path.stat()
        manifest = _android(path, stat.st_mtime_ns, path.with_suffix(".json").stat().st_mtime_ns, stat.st_size)
    except (OSError, ValueError, TypeError, RuntimeError):
        return None
    return (path, manifest) if manifest else None


def android():
    published = android_package()
    return published[1] if published else None


@functools.lru_cache(maxsize=2)
def _read(path: Path, stamp: int, size: int) -> dict:
    with path.open('rb') as source:
        digest = core.file_sha256(iter(lambda: source.read(256 << 10), b""))
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            prefix = 'studio-agent/' if 'studio-agent/studio_agent/__init__.py' in archive.namelist() else ''
            info = archive.getinfo(prefix + 'studio_agent/__init__.py')
            if info.file_size > 4096:
                raise ValueError('version')
            return core.agent_zip_release(archive.read(info), digest, size)


def release(path: Path) -> dict | None:
    try:
        stat = path.stat()
        if not 0 < stat.st_size <= MAX_PACKAGE:
            return None
        return _read(path, stat.st_mtime_ns, stat.st_size).copy()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None
