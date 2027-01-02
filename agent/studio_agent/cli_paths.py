"""Локальные пути установок, общие для запуска и сведений о программах."""

import os
import shutil
from pathlib import Path

from . import host
from .native import core

files = core.cli_files


def matches(root, *patterns):
    return core.cli_matches(root, patterns)


def on_path(name):
    unix = host.MACOS or host.LINUX
    first = host.find_tool(name) if unix else shutil.which(name)
    candidates = [Path(first)] if first and Path(first).name.casefold() == name.casefold() else []
    candidates.extend(Path(part) / name for part in os.environ.get("PATH", "").split(os.pathsep) if part)
    return files(path for path in candidates if not unix or os.access(path, os.X_OK))


def npm_roots(name):
    """Каталоги глобальных node_modules, включая установки из пользовательского prefix и nvm."""
    windows = not (host.MACOS or host.LINUX)
    launchers = on_path(name + (".cmd" if windows else ""))
    prefix = os.environ.get("NPM_CONFIG_PREFIX") or os.environ.get("npm_config_prefix")
    return core.cli_npm_roots(launchers, windows, prefix, os.environ.get("APPDATA"))
