"""Сверка файлов с отдельной копией базы без записи."""
import os
from pathlib import Path
import re
import stat

from .reference_backup_report import reconcile_report


def backup_inventory(folder, expected, list_paths):
    def unreadable(error):
        raise error

    available = set()
    for user in folder.iterdir():
        if not re.fullmatch(r"u[0-9]+", user.name) or not stat.S_ISDIR(user.lstat().st_mode):
            continue
        for directory, _, names in os.walk(user, onerror=unreadable):
            for name in names:
                file = Path(directory) / name
                if stat.S_ISREG(file.lstat().st_mode):
                    available.add(file.relative_to(folder).as_posix())
    return reconcile_report(expected, available, list_paths)
