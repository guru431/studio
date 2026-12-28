"""Версия приложения Studio; меняется при каждом выпуске сервера и интерфейса."""

import os
from pathlib import Path

from studio_native import core

VERSION = "0.160.1"


def _revision():
    value = os.environ.get("STUDIO_REVISION", "")
    if not value:
        try:
            value = Path(__file__).with_name(".revision").read_text(encoding="ascii").strip()
        except FileNotFoundError:
            pass
    return core.studio_revision(value)


REVISION = _revision()


def instance(origin):
    return core.studio_instance(origin)
