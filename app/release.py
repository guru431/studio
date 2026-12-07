"""Версия приложения Studio; меняется при каждом выпуске сервера и интерфейса."""

import hashlib
import os
import re
from pathlib import Path

VERSION = "0.104.2"


def _revision():
    value = os.environ.get("STUDIO_REVISION", "")
    if not value:
        try:
            value = Path(__file__).with_name(".revision").read_text(encoding="ascii").strip()
        except FileNotFoundError:
            pass
    return value if re.fullmatch(r"[a-f0-9]{40}", value) else "development"


REVISION = _revision()


def instance(origin):
    return hashlib.sha256(origin.rstrip("/").lower().encode()).hexdigest()[:16]
