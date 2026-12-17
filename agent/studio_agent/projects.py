"""Проекты — подпапки первого уровня разрешённых папок проектов (протокол §5)."""

import hashlib
import os
import stat
import threading
import time
from pathlib import Path

from . import limits
from .errors import Refused
from .files import _parts, inside

HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM


def pid(name: str) -> str:
    """Первые 16 знаков hex sha256 имени папки (UTF-8 как отдала ОС, одинокие суррогаты — как есть)."""
    return hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _key(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def code_size_key(path: Path) -> str:
    """Путь из каталога уже разрешён. Хеш различает и смену корня при прежнем pid."""
    return pid(os.path.normcase(path))


def roots(config) -> list[str]:
    """Настройки, список или прежний одиночный путь; дубли настоящих путей исключены."""
    paths = getattr(config, "projects_roots", None)
    if paths is None:
        paths = [os.fspath(config)] if isinstance(config, (str, os.PathLike)) else config
    seen, result = set(), []
    for path in paths:
        if path and (key := _key(path)) not in seen:
            seen.add(key)
            result.append(os.fspath(path))
    return result


def project_id(config, root, name: str) -> str:
    """Прежняя папка сохраняет pid имени; у остальных папок постоянное пространство абсолютного пути."""
    paths = roots(config)
    legacy = getattr(config, "projects_legacy_root", "") or (paths[0] if paths else "")
    key = _key(root)
    space = getattr(config, "project_namespaces", {}).get(key, "" if legacy and key == _key(legacy) else key)
    return pid(space + "\0" + name) if space else pid(name)


def valid_name(name) -> bool:
    """Одна видимая папка Windows; путь и имена устройств не принимаются."""
    if not isinstance(name, str) or not 1 <= len(name) <= 120 or name.startswith("."):
        return False
    try:
        return len(_parts(name)) == 1
    except Refused:
        return False


def list_roots(config) -> list[dict]:
    """Папки для выбора владельцем; id остаётся прежним при перестановке настроек."""
    return [{"id": pid(_key(root)), "path": os.path.realpath(root)} for root in roots(config)]


def create_project(config, root_id: str, name: str) -> dict:
    """Новая пустая папка только в выбранном разрешённом корне, без перезаписи."""
    if not valid_name(name):
        raise Refused("invalid", "укажите имя новой папки, до 120 знаков, без разделителей пути")
    root = next((Path(item["path"]) for item in list_roots(config) if item["id"] == root_id), None)
    if root is None:
        raise Refused("not_found", "папка проектов больше не разрешена — обновите список")
    target = root / name
    if not inside(str(root), os.path.realpath(target)):
        raise Refused("outside")
    try:
        target.mkdir()  # Без parents/exist_ok: корень не создаём, существующее не трогаем.
    except FileExistsError:
        raise Refused("exists", "проект или файл с таким именем уже существует") from None
    except (FileNotFoundError, NotADirectoryError):
        raise Refused("not_found", "папка проектов недоступна на компьютере") from None
    except PermissionError:
        raise Refused("read_only", "нет прав на создание проекта в этой папке") from None
    except OSError:
        raise Refused("busy", "не удалось создать проект — проверьте папку на компьютере") from None
    return {"pid": project_id(config, root, name), "name": name}


def scan_catalog(config) -> tuple[list[tuple[dict, Path]], bool]:
    """Публичная строка и локальный путь: пути остаются только внутри моста."""
    items, seen = [], set()
    complete = True
    paths = roots(config)
    for root in paths:
        try:
            real_root = os.path.realpath(root)
            with os.scandir(real_root) as children:
                entries = list(children)
        except OSError:
            complete = False
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                if attrs & (HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT) or not entry.is_dir(follow_symlinks=False):
                    continue
                path = Path(os.path.realpath(entry.path))
                key = _key(path)
                if not inside(real_root, path) or key in seen:
                    continue
            except OSError:
                complete = False
                continue
            seen.add(key)
            ident = project_id(config, root, entry.name)
            row = {"pid": ident, "name": entry.name}
            items.append((row, path))
    counts = {}
    for row, _ in items:
        counts[row["name"].casefold()] = counts.get(row["name"].casefold(), 0) + 1
    for row, path in items:
        if counts[row["name"].casefold()] > 1:
            # Последние знаки id различают и папки с одинаковым именем родителя, без передачи полного пути.
            row["name"] += f" · {path.parent.name} · {row['pid'][-6:]}"
    items.sort(key=lambda item: (item[0]["name"].casefold(), item[0]["name"]))
    return items, complete


def catalog(config) -> list[tuple[dict, Path]]:
    return scan_catalog(config)[0]


def list_projects(root) -> list[dict]:
    """`[{\"pid\", \"name\"}]` по имени: без скрытых, системных папок и ссылок; корня нет — `[]`."""
    return [row for row, _ in catalog(root)]


def find_project(root, project: str) -> Path:
    """Настоящий путь проекта по `pid`; нет — `not_found` «нет такого проекта»."""
    for row, path in catalog(root):
        if row["pid"] == project:
            return path
    raise Refused("not_found", "нет такого проекта")


def parent_root(config, project) -> str:
    """Рабочая копия создаётся рядом с проектом внутри той же разрешённой папки."""
    for root in roots(config):
        if _key(Path(project).parent) == _key(root):
            return os.path.realpath(root)
    raise Refused("outside")


class Catalog:
    """Короткий индекс; каждый найденный проект заново проверяется перед использованием."""
    def __init__(self, *, now=time.monotonic, ttl=5):
        self.now, self.ttl = now, ttl
        self.lock = threading.Lock()
        self.signature = None
        self.until = 0
        self.items = []
        self.complete = False

    def _read(self, config, refresh=False):
        paths = roots(config)
        stamps = []
        for root in paths:
            try:
                stamps.append((_key(root), os.stat(root).st_mtime_ns))
            except OSError:
                stamps.append((_key(root), None))
        signature = (tuple(stamps), getattr(config, "projects_legacy_root", ""))
        if refresh or signature != self.signature or self.until <= self.now():
            self.items, self.complete = scan_catalog(config)
            self.signature, self.until = signature, self.now() + self.ttl
        return self.items

    def list(self, config, *, refresh=False, sizes=None):
        return self.snapshot(config, refresh=refresh, sizes=sizes)["items"]

    def snapshot(self, config, *, refresh=False, sizes=None):
        with self.lock:
            items = []
            for row, path in self._read(config, refresh):
                # `dir` — настоящий путь папки для ссылок на файлы в ответах владельцу (протокол §5); участнику
                # совместного проекта его убирает `Agent._dispatch`, в журнал он не идёт.
                item = {**row, "dir": os.fspath(path)}
                if sizes and (size := sizes.get(code_size_key(path))) is not None:
                    item.update(last_code_bytes=size, code_size_version=limits.CODE_SIZE_VERSION)
                items.append(item)
            return {"items": items, "complete": self.complete}

    def create(self, config, root_id, name):
        with self.lock:
            row = create_project(config, root_id, name)
            self.signature = None
            return row

    def find(self, config, project):
        with self.lock:
            items = self._read(config)
            for row, path in items:
                if row["pid"] != project:
                    continue
                try:
                    attrs = path.lstat()
                    forbidden = HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT
                    # `path` — настоящий путь (`catalog`), корень сверяется тоже настоящим: корень-ссылка, `subst`
                    # и подключённый сетевой диск иначе давали «нет такого проекта» видимому проекту.
                    if (not stat.S_ISDIR(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0) & forbidden
                            or not any(_key(path.parent) == _key(root) and inside(os.path.realpath(root), path)
                                       for root in roots(config))):
                        break
                    return path
                except OSError:
                    break
        raise Refused("not_found", "нет такого проекта")
