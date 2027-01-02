"""Один обход дерева: только размеры и числа файлов/папок, без чтения содержимого."""

import os
import stat
import time

from . import files
from .errors import Refused
from .native import core

MAX_SECONDS = 20
MAX_DIRS = 5000
MAX_BYTES = 4 * 1024 * 1024  # запас под ASCII-JSON кадра; длинные имена тоже ограничены


def scan(project, path="", *, now=time.time, monotonic=time.monotonic):
    target = files.resolve(project, path)
    if not target.is_dir():
        raise Refused("not_found", files.NO_DIR)
    deadline = monotonic() + MAX_SECONDS
    stats = core.FolderStats(path, MAX_DIRS, MAX_BYTES)
    while (relative := stats.next_directory()) is not None:
        if monotonic() >= deadline:
            stats.incomplete()
            break
        try:
            # Повторная проверка границы перед каждой папкой: её могли заменить ссылкой во время обхода.
            directory = files.resolve(project, relative)
            with os.scandir(directory) as entries:
                for entry in entries:
                    if monotonic() >= deadline:
                        stats.incomplete()
                        break
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        stats.incomplete()
                        continue
                    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        stats.link()
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        child = f"{relative}/{entry.name}" if relative else entry.name
                        try:
                            files._parts(child)
                        except Refused:
                            child = None
                        stats.directory(child)
                    elif stat.S_ISREG(info.st_mode):
                        stats.file(info.st_size)
        except (OSError, Refused):
            stats.incomplete()
    return stats.result(int(now()))
