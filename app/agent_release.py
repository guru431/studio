"""Версия и контрольная сумма именно того ZIP, который публикует выкладка."""
import functools
import hashlib
import json
import os
import re
import zipfile
from pathlib import Path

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
    if (not isinstance(data, dict) or set(data) != {"version", "version_code", "min_api", "package", "size",
                                                    "sha256", "certificate_sha256", "revision"}
            or data["package"] != "studio.agent.android" or data["size"] != size
            or not VERSION.fullmatch(data["version"]) or type(data["version_code"]) is not int
            or data["version_code"] < 1 or type(data["min_api"]) is not int or data["min_api"] < 30
            or not re.fullmatch("[0-9a-f]{40}", data["revision"])
            or not re.fullmatch("[0-9a-f]{64}", data["certificate_sha256"])):
        return None
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != data["sha256"]:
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
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            prefix = 'studio-agent/' if 'studio-agent/studio_agent/__init__.py' in archive.namelist() else ''
            info = archive.getinfo(prefix + 'studio_agent/__init__.py')
            if info.file_size > 4096:
                raise ValueError('version')
            match = re.search(rb'^VERSION = "([0-9.]+)"\r?$', archive.read(info), re.MULTILINE)
    if match is None or not VERSION.fullmatch(version := match[1].decode('ascii')):
        raise ValueError('version')
    return {'version': version, 'sha256': digest, 'size': size}


def release(path: Path) -> dict | None:
    try:
        stat = path.stat()
        if not 0 < stat.st_size <= MAX_PACKAGE:
            return None
        return _read(path, stat.st_mtime_ns, stat.st_size).copy()
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None
