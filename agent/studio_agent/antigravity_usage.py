"""Read account quota through the installed Antigravity CLI."""

import json
import subprocess

from . import antigravity_cli, host, subscription
from .native import core

NO_QUOTA = "Antigravity CLI не сообщил остатки лимитов"
CANNOT_READ = "Не удалось получить лимиты Antigravity через CLI"
MAX_WINDOWS = 50
MAX_RESPONSE = 512 * 1024


def _empty(now, reason):
    data = subscription.empty("antigravity", now, reason)
    data.update(source="Antigravity CLI", windows=[])
    data["statistics"].update(source=data["source"], reason="Antigravity CLI не сообщает накопленную статистику")
    return data


def parse(payload, now):
    return core.antigravity_quota(_empty(now, NO_QUOTA), payload, MAX_WINDOWS)


def read(path, root, now):
    if path is None:
        return _empty(now, "В комплекте моста нет Antigravity CLI")
    try:
        result = subprocess.run([str(path), "usage", "--json"], cwd=root, env=antigravity_cli.environment(),
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=20, creationflags=host.NO_WINDOW)
        if len(result.stdout) > MAX_RESPONSE:
            return _empty(now, CANNOT_READ)
        if result.returncode != 0:
            diagnostic = (result.stderr[:4096] + result.stdout[:4096]).lower()
            if b"api key" in diagnostic:
                return _empty(now, "Лимиты подписки Antigravity доступны при входе через Google")
            if b"unknown command" in diagnostic:
                return _empty(now, "Для просмотра лимитов обновите Antigravity CLI до версии 1.5.22 или новее")
            return _empty(now, CANNOT_READ)
        return parse(json.loads(result.stdout), now)
    except (OSError, ValueError, subprocess.SubprocessError):
        return _empty(now, CANNOT_READ)
