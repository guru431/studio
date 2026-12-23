"""Read account quota through the installed Antigravity CLI."""

import json
import re
import subprocess

from . import antigravity_cli, host, subscription

NO_QUOTA = "Antigravity CLI не сообщил остатки лимитов"
CANNOT_READ = "Не удалось получить лимиты Antigravity через CLI"
PERIODS = {period: (label, minutes) for period, (_, label, minutes) in
           zip(("5h", "weekly", "monthly"), subscription.WINDOWS)}
BUCKET_ID = re.compile(r"[A-Za-z0-9_.-]{1,100}")
MAX_WINDOWS = 50
MAX_RESPONSE = 512 * 1024


def _empty(now, reason):
    data = subscription.empty("antigravity", now, reason)
    data.update(source="Antigravity CLI", windows=[])
    data["statistics"].update(source=data["source"], reason="Antigravity CLI не сообщает накопленную статистику")
    return data


def parse(payload, now):
    data = _empty(now, NO_QUOTA)
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return data
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        return data
    content = command.get("data")
    groups = content.get("groups") if isinstance(content, dict) else None
    if not isinstance(groups, list):
        return data
    windows = {}
    for group in groups[:MAX_WINDOWS]:
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        name = group.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        for bucket in group["buckets"][:MAX_WINDOWS]:
            if not isinstance(bucket, dict) or len(windows) >= MAX_WINDOWS:
                continue
            ident, period = bucket.get("id"), bucket.get("window")
            if not isinstance(ident, str) or not BUCKET_ID.fullmatch(ident) or not isinstance(period, str):
                continue
            remaining = subscription.number(bucket.get("remaining_fraction"))
            if remaining is None or remaining > 1:
                continue
            label, minutes = PERIODS.get(period, (bucket.get("name"), None))
            if not isinstance(label, str) or not label.strip():
                continue
            windows.setdefault(ident, subscription.window(
                ident, f"{name.strip()[:120]} · {label.strip()[:70]}", minutes,
                round((1 - remaining) * 100, 2), bucket.get("reset_time")))
    if windows:
        data.update(available=True, windows=list(windows.values()))
        del data["message"]
    return data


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
