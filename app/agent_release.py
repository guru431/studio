"""Версия и контрольная сумма именно того ZIP, который публикует выкладка."""
import functools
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
    return core.agent_apk_release(path, path.with_suffix(".json"), size)


def android_package():
    """Закрепить путь к проверенной версии на время выдачи пакета."""
    return core.android_package(APK, _android)


def android():
    published = android_package()
    return published[1] if published else None


@functools.lru_cache(maxsize=2)
def _read(path: Path, stamp: int, size: int) -> dict:
    return core.desktop_package_info(path, size)


def release(path: Path) -> dict | None:
    return core.desktop_package(path, MAX_PACKAGE, _read, zipfile.BadZipFile)
