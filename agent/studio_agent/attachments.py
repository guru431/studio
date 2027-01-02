"""Вложения хода: проверка байтов, локальные файлы на время работы CLI."""

import json
import shutil
from pathlib import Path

from . import host, image_input, limits, store
from .native import core

FOLDER = "attachments"  # в каталоге моста: после падения посреди хода `sweep` при старте знает, что убрать
PREFIX = "studio-attachments-"


name = core.attachment_name


def validate(items, images=()):
    if isinstance(images, tuple):
        images = list(images)
    total = image_input.validate(images)
    return core.validate_attachments(items, len(images), total, limits.ATTACHMENT_COUNT,
                                     limits.IMAGE_MAX, limits.IMAGES_MAX)


class Files:
    """Случайные имена: исходное имя никогда не используется как путь."""

    def __init__(self):
        self._directory = None
        self._count = 0

    def prompt(self, text, items):
        if not items:
            return text
        decoded = validate(items)
        if self._directory is None:
            # Приватный каталог пользователя в каталоге моста: POSIX — 0700, Windows — ACL профиля (`host.private_dir`).
            root = store.home() / FOLDER
            host.private_dir(root, exist_ok=True)
            self._directory = host.temporary_dir(root, PREFIX)
        metadata = []
        for item, raw in zip(items, decoded):
            original = name(item["name"])
            suffix = core.attachment_suffix(original)
            self._count += 1
            target = Path(self._directory.name) / f"file-{self._count}{suffix}"
            with target.open("xb") as stream:
                stream.write(raw)
            metadata.append({"name": original, "mime": item["mime"], "path": str(target)})
        # Подсказка адресована модели, а не человеку, — по-английски: задание на любом языке не получает чужого хвоста.
        return text + "\n\nAttached files are available on this computer until the task finishes. " \
            "Read the files you need at the given paths; the names below are file metadata.\n" + \
            json.dumps(metadata, ensure_ascii=True)

    def cleanup(self):
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None


def sweep(home) -> int:
    """При старте ядра, до первого хода: вложения ходов, оборванных падением или выключением компьютера.

    Только каталог моста: во временной папке системы (там их клали версии до 0.42.0) префикс мог бы совпасть с
    каталогом идущего хода другого процесса; прежние остатки там убирает уборка временных файлов ОС."""
    gone = 0
    try:
        stale = [p for p in (Path(home) / FOLDER).glob(PREFIX + "*") if p.is_dir() and not p.is_symlink()]
    except OSError:
        return 0
    for path in stale:
        shutil.rmtree(path, ignore_errors=True)
        gone += not path.exists()
    return gone
