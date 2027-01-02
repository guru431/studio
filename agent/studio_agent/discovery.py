"""Подсказки путей, поиск по содержимому файлов и ограниченный поиск по локальной истории. Без постоянного индекса
и журналирования."""

import asyncio
import os
import stat
import time
import weakref

from . import files, limits
from .errors import Refused
from .native import core

IGNORED = frozenset((".git", ".hg", ".svn", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
                     "target", ".next", ".cache", ".pytest_cache", ".mypy_cache", ".ssh", ".aws"))
PRIVATE = frozenset((".env", "vault.env", "auth.json", "credentials.json", "pin.bin"))
MAX_FILES = 5000
MAX_DIRS = 1000
MAX_SECONDS = 3
MAX_CHATS = 60
MAX_MESSAGES = 1500
SEARCH_SECONDS = 15
GREP_SECONDS = 10
GREP_HITS = 100
GREP_PER_FILE = 10


def _walk(project, start, deadline, state, monotonic):
    """Пути обычных файлов ниже `start` (генератор): без служебных каталогов, известных файлов секретов, symlink и
    reparse points; пределы — `deadline`, MAX_DIRS каталогов, MAX_FILES файлов. Неполный обход —
    `state["complete"] = False`."""
    walk = core.FileWalk(start, IGNORED, PRIVATE, MAX_DIRS, MAX_FILES)
    while (relative := walk.next_directory()) is not None:
        if monotonic() >= deadline:
            state["complete"] = False
            break
        try:
            with os.scandir(files.resolve(project, relative)) as iterator:
                for entry in iterator:
                    if monotonic() >= deadline or walk.full():
                        state["complete"] = False
                        break
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                            continue
                        path = f"{relative}/{entry.name}" if relative else entry.name
                        files._parts(path)
                        name = entry.name.casefold()
                        if stat.S_ISDIR(info.st_mode):
                            walk.directory(path, name)
                            if not walk.complete:
                                state["complete"] = False
                        elif stat.S_ISREG(info.st_mode) and walk.file(name):
                            yield path, info
                    except (OSError, Refused):
                        state["complete"] = False
        except (OSError, Refused):
            state["complete"] = False
    if not walk.complete:
        state["complete"] = False


def suggest(project, query, *, monotonic=time.monotonic, limit=50):
    """Только имена; не следуем reparse points, результат явно помечает предел обхода."""
    deadline = monotonic() + MAX_SECONDS
    state = {"complete": True}
    paths = [path for path, _ in _walk(project, "", deadline, state, monotonic)]
    return core.suggest_paths(paths, query.strip(), state["complete"], limit)


class FileIndex:
    """Восемь индексов имён на 30 с; одновременные запросы не запускают повторные обходы."""

    def __init__(self, *, now=time.monotonic):
        self.now, self.cache, self.locks = now, {}, weakref.WeakValueDictionary()

    async def read(self, project, query):
        key = os.path.normcase(os.path.realpath(project))
        async with self.locks.setdefault(key, asyncio.Lock()):
            hit = self.cache.get(key)
            if hit is None or self.now() - hit[0] >= 30:
                data = await asyncio.to_thread(suggest, project, "", limit=None)
                self.cache.pop(key, None)
                self.cache[key] = (self.now(), data)
                while len(self.cache) > 8:
                    self.cache.pop(next(iter(self.cache)))
            else:
                data = hit[1]
        return core.suggest_paths(data["items"], query.strip(), data["complete"], 50)


def grep(project, path, query, *, monotonic=time.monotonic):
    """Строки с `query` (без регистра, ё = е) в файлах папки `path` (0.47.0): обход и исключения — как у подсказок
    (`_walk`), файл больше `limits.TEXT_MAX`, с NUL или не UTF-8 — пропуск, общий срок GREP_SECONDS. До GREP_HITS
    строк, из одного файла — до GREP_PER_FILE; `more` — совпадений больше показанных. Ничего не запоминает."""
    target = files.resolve(project, path)
    if not target.is_dir():
        raise Refused("not_found", files.NO_DIR)
    query = query.strip()
    if not query:
        return {"items": [], "complete": True, "more": False}
    deadline = monotonic() + GREP_SECONDS
    state = {"complete": True}
    search = core.FileSearch(query, GREP_HITS, GREP_PER_FILE)
    for relative, info in _walk(project, path, deadline, state, monotonic):
        if info.st_size > limits.TEXT_MAX:
            continue
        try:
            with open(files.resolve(project, relative), "rb") as source:
                data = source.read(limits.TEXT_MAX + 1)
        except (OSError, Refused):
            state["complete"] = False
            continue
        if search.add(relative, data, limits.TEXT_MAX):
            break
    return search.result(state["complete"])


async def search(query, catalog, history, *, monotonic=time.monotonic, timeout=SEARCH_SECONDS):
    """Чтение через существующие адаптеры CLI. Пределы относятся ко всему запросу."""
    if not query.strip():
        return {"items": [], "complete": True, "scanned": 0}
    ordered = sorted(catalog, key=lambda row: row.get("modified") or 0, reverse=True)
    search = core.HistorySearch(query, MAX_MESSAGES, len(ordered) <= MAX_CHATS)
    deadline = monotonic() + timeout
    for row in ordered[:MAX_CHATS]:
        if monotonic() >= deadline or search.full():
            search.incomplete()
            break
        before = None
        try:
            while True:
                remaining = deadline - monotonic()
                if remaining <= 0 or search.full():
                    search.incomplete()
                    break
                page = await asyncio.wait_for(history(row, before), remaining)
                before = search.page(page, before)
                if before is None:
                    break
        except Exception:
            # Исчезнувший чат/отказ одного CLI не скрывает найденное в остальных.
            search.incomplete()
        search.finish_chat(row)
    return search.result()
