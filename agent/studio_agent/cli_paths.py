"""Локальные пути установок, общие для запуска и сведений о программах."""

import os
import shutil
from pathlib import Path

from . import host


def files(paths):
    found = {}
    for path in paths:
        try:
            if path.is_absolute() and path.is_file():
                found.setdefault(path.resolve(), path)
        except OSError:
            continue
    return list(found.values())


def matches(root, *patterns):
    if not root.is_absolute():
        return []
    found = []
    for pattern in patterns:
        for path in root.glob(pattern):
            try:
                found.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
    return files(path for _, path in sorted(found, reverse=True))


def on_path(name):
    unix = host.MACOS or host.LINUX
    first = host.find_tool(name) if unix else shutil.which(name)
    candidates = [Path(first)] if first and Path(first).name.casefold() == name.casefold() else []
    candidates.extend(Path(part) / name for part in os.environ.get("PATH", "").split(os.pathsep) if part)
    return files(path for path in candidates if not unix or os.access(path, os.X_OK))


def npm_roots(name):
    """Каталоги глобальных node_modules, включая установки из пользовательского prefix и nvm."""
    windows = not (host.MACOS or host.LINUX)
    suffix = "node_modules" if windows else "lib/node_modules"
    launchers = on_path(name + (".cmd" if windows else ""))
    prefixes = [path.parent if windows else path.parent.parent for path in launchers]
    if prefix := os.environ.get("NPM_CONFIG_PREFIX") or os.environ.get("npm_config_prefix"):
        prefixes.append(Path(prefix))
    if windows and (appdata := os.environ.get("APPDATA")):
        prefixes.append(Path(appdata) / "npm")
    return list(dict.fromkeys(prefix / suffix for prefix in prefixes if prefix.is_absolute()))
