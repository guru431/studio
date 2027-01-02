"""Манифест проекта и приём копии в разрешённой папке моста."""

import base64
import hashlib
import json
import os
import stat
import subprocess
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import files, gitinfo, host, projects
from .errors import Refused
from .native import core

CHUNK = 4 * 1024 * 1024
MANIFEST_MAX = 20 * 1024 * 1024  # вместе два манифеста могут поместиться в кадр
ENTRY_MAX = 150_000
EXCLUDE_MAX = 64
REPARSE = stat.FILE_ATTRIBUTE_REPARSE_POINT
DIRECTORY = ["dir", "", 0, 0]
SKIPPED = ["skip", "", 0, 0]
SQLITE = "sqlite"
SQLITE_JOURNAL = "sqlite-journal"
SQLITE_MAGIC = b"SQLite format 3\x00"
REMOTE_KEY = r"^remote\.(origin|github)\.url$"
DISCOVERY_SEC = 20
DISCOVERY_MAX = 100


def serial(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def fingerprint(entries) -> str:
    return files.version(serial(entries))


def _repository_id(url: str) -> str | None:
    """Идентичность сетевого remote без имени пользователя, пароля, параметров и транспорта."""
    normalized = core.mirror_url(url)
    if normalized is None:
        return None
    try:
        parsed = urlsplit(normalized)
        key = core.mirror_identity(parsed.scheme, parsed.hostname, parsed.port, unquote(parsed.path, errors="strict"))
    except ValueError:
        return None
    return fingerprint(key) if key else None


def _repositories(project: Path) -> set[str]:
    try:
        # Читается только собственный обычный .git/config. Include и сетевые операции не нужны.
        config = files._mutation_path(project, ".git/config")
        info = config.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            return set()
        result = gitinfo.run(project, ["config", "--no-includes", "--file", str(config), "-z",
                                       "--get-regexp", REMOTE_KEY], timeout=2)
    except (OSError, Refused, subprocess.TimeoutExpired):
        return set()
    if result.returncode != 0:
        return set()
    return {ident for url in core.mirror_urls(result.stdout) if (ident := _repository_id(url))}


def identity(config, project: Path) -> dict:
    """Имя и remotes проекта; `root`/`folder` — разрешённая папка проектов, если проект лежит прямо в ней."""
    found = {"name": project.name, "repositories": sorted(_repositories(project))[:16]}
    parent = os.path.normcase(os.path.realpath(project.parent))
    for root in projects.list_roots(config):
        if os.path.normcase(root["path"]) == parent:
            found["root"], found["folder"] = root["id"], root["path"]
            break
    return found


def valid_repositories(value) -> bool:
    return core.mirror_repositories(value)


def candidates(config, name: str, repositories: list[str], *, now=time.monotonic) -> dict:
    """Похожие папки в локальном каталоге. Известные разные remotes исключают совпадение только по имени."""
    deadline = now() + DISCOVERY_SEC
    roots = {Path(root["path"]): root for root in projects.list_roots(config)}
    wanted = unicodedata.normalize("NFC", name).casefold()
    catalog, complete = projects.scan_catalog(config)
    catalog.sort(key=lambda entry: unicodedata.normalize("NFC", entry[1].name).casefold() != wanted)
    source_ids = set(repositories)
    items = []
    for row, path in catalog:
        if now() >= deadline or len(items) == DISCOVERY_MAX:
            return {"items": items, "complete": False}
        if path.parent not in roots or not projects.valid_name(path.name):
            continue
        same_name = unicodedata.normalize("NFC", path.name).casefold() == wanted
        if not same_name and not source_ids:
            continue
        local = _repositories(path) if source_ids else set()
        if source_ids & local:
            match = "repository"
        elif same_name and not (source_ids and local):
            match = "name"
        else:
            continue
        root = roots[path.parent]
        items.append({"pid": row["pid"], "root": root["id"], "folder": root["path"], "name": path.name, "match": match})
    return {"items": items, "complete": complete}


def target(config, root_id, name) -> Path:
    for root in projects.list_roots(config):
        if root["id"] == root_id and projects.valid_name(name):
            path = Path(root["path"]) / name
            if not path.parent.is_dir() or path.parent.resolve() != path.parent:
                raise Refused("outside")
            info = _stat(path)
            if info is not None and (_reparse(info) or not stat.S_ISDIR(info.st_mode) or path.resolve() != path):
                raise Refused("outside", "путь назначения должен быть обычной папкой проекта")
            if info is None:
                return path
            # На томах без учёта регистра pid должен соответствовать настоящему имени папки.
            wanted = unicodedata.normalize("NFC", name).casefold()
            with os.scandir(path.parent) as siblings:
                for entry in siblings:
                    if entry.name == name:
                        return path
                    if unicodedata.normalize("NFC", entry.name).casefold() == wanted:
                        actual = Path(entry.path)
                        if info.st_ino and os.path.samestat(info, actual.lstat()):
                            return actual
            raise Refused("conflict", "папка зеркала была заменена")
    raise Refused("not_found", "папка проектов больше не разрешена — обновите список")


def _stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def destination(config, root_id, name, *, metadata_only=False, exclude=(), reasons=False, patterns=(), revisions=False):
    path = target(config, root_id, name)
    if metadata_only:
        _standalone_git(path)
    data = {"exists": _stat(path) is not None} if metadata_only else scan(path, exclude, reasons, patterns=patterns,
                                                                       revisions=revisions)
    return {**data, "pid": projects.project_id(config, path.parent, path.name), "folder": str(path.parent)}


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _reparse(info):
    return getattr(info, "st_file_attributes", 0) & REPARSE


def _standalone_git(root):
    git = _stat(root / ".git")
    if git is not None and (not stat.S_ISDIR(git.st_mode) or _reparse(git)):
        raise Refused("conflict", "Папка использует внешний каталог Git. Выберите основной репозиторий или отдельный клон.")


def _verify_links(root, entries):
    for relative, entry in entries.items():
        if entry[0] == "link":
            path = root.joinpath(*files._parts(relative))
            if not path.is_symlink() or os.readlink(path) != entry[1] or not _safe_link(root, path, entry[1]):
                raise Refused("outside")


def _safe_link(root, path, link):
    if not link or len(link) > 1024 or any(ord(c) < 32 or c == ":" for c in link) or Path(link).anchor:
        return False
    try:
        current = path.parent
        for part in Path(link).parts:
            if part == ".." and not current.is_dir():
                return False
            current /= part
            if not files.inside(str(root), os.path.realpath(current)):
                return False
        return True
    except (OSError, ValueError):
        return False


def _revision(stream, info):
    changed = info.st_ctime_ns
    if os.name == "nt":
        import ctypes
        import msvcrt

        class FileTimes(ctypes.Structure):
            _fields_ = [("created", ctypes.c_int64), ("accessed", ctypes.c_int64), ("written", ctypes.c_int64),
                        ("changed", ctypes.c_int64), ("attributes", ctypes.c_uint32)]

        times = FileTimes()
        if not ctypes.windll.kernel32.GetFileInformationByHandleEx(
                ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno())), 0, ctypes.byref(times), ctypes.sizeof(times)):
            return None
        changed = times.changed
    return fingerprint([info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, changed])[:32]


def _entry(root, path, info, *, revisions=False):
    if stat.S_ISLNK(info.st_mode):
        value = os.readlink(path)
        if not _safe_link(root, path, value):
            return SKIPPED
        return ["link", value, 0, int(path.is_dir())]
    if _reparse(info):
        return SKIPPED
    if stat.S_ISDIR(info.st_mode):
        return DIRECTORY
    if not stat.S_ISREG(info.st_mode):
        return SKIPPED
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        # Windows fstat и lstat могут возвращать разные st_ctime для одного файла.
        if _stamp(info)[:4] != _stamp(opened)[:4]:
            raise Refused("conflict", "файлы проекта изменились во время проверки")
        revision = _revision(stream, opened) if revisions else None
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
        if revision is not None and revision != _revision(stream, os.fstat(stream.fileno())):
            raise Refused("conflict", "файлы проекта изменились во время проверки")
    if _stamp(info) != _stamp(path.lstat()):
        raise Refused("conflict", "файлы проекта изменились во время проверки")
    entry = ["file", sha, info.st_size, int(bool(info.st_mode & 0o111)) if os.name != "nt" else 0]
    return [*entry, revision] if revisions else entry


def valid_exclude(value) -> bool:
    """Постоянные исключения зеркала: точные относительные пути, без шаблонов; `.git` целиком переносится всегда."""
    return core.mirror_exclusions(value, False, EXCLUDE_MAX, files.WINDOWS, files.limits.PATH_MAX, files._upload_folders)


def valid_patterns(value) -> bool:
    return core.mirror_exclusions(value, True, EXCLUDE_MAX, files.WINDOWS, files.limits.PATH_MAX, files._upload_folders)


def _plain(path):
    """lstat обычного файла (не ссылки и не reparse), иначе None."""
    try:
        info = path.lstat()
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) and not _reparse(info) else None


def _is_sqlite(path) -> bool:
    if _plain(path) is None:
        return False
    try:
        with path.open("rb") as stream:
            return stream.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
    except OSError:
        return False


def _size(path) -> int:
    info = _plain(path)
    return info.st_size if info else 0


def _sqlite_skips(folder, names):
    """Служебные файлы базы SQLite — всегда пропуск; сама база — если её `-wal` или `-journal` непуст."""
    skips = {}
    for name, base, journal in core.sqlite_journals(names):
        if _plain(folder / name) is not None and _is_sqlite(folder / base):
            skips[name] = SQLITE_JOURNAL
            if journal and _size(folder / name) > 0:
                skips[base] = SQLITE
    return skips


def scan(root: Path, exclude=(), reasons: bool = False, *, patterns=(), revisions=False) -> dict:
    """Все доступные обычные файлы и пустые папки, в том числе .git и gitignored. Исключённый путь — запись
    «пропущен» без чтения и обхода: план его не переносит и в копии не удаляет. Открытая база SQLite и её
    служебные файлы — тоже пропуск; с `reasons` причина названа (`SQLITE`, `SQLITE_JOURNAL`)."""
    rules = core.MirrorRules(set(exclude or ()), patterns, os.name == "nt")
    try:
        info = _stat(root)
        if info is None:
            return {"entries": None}
        if _reparse(info) or not stat.S_ISDIR(info.st_mode) or root.resolve() != root:
            raise Refused("outside", "путь назначения должен быть обычной папкой проекта")
        _standalone_git(root)
        entries = {}
        folders = [root]
        while folders:
            folder = folders.pop()
            if folder.resolve(strict=True) != folder or _reparse(folder.lstat()):
                raise Refused("outside")
            with os.scandir(folder) as listing:
                children = list(listing)
            sqlite = _sqlite_skips(folder, {child.name for child in children})
            for child in children:
                path = Path(child.path)
                relative = path.relative_to(root).as_posix()
                try:
                    files._parts(relative)
                    skip = rules.excluded(relative)
                except Refused:
                    if len(relative) > files.limits.PATH_MAX:
                        raise
                    # Имя, которого протокол на этой ОС не принимает, — «пропущен», а не отказ всего обхода.
                    skip = True
                if skip:
                    entry = SKIPPED
                elif child.name in sqlite:
                    entry = ["skip", sqlite[child.name], 0, 0] if reasons else SKIPPED
                else:
                    # DirEntry.stat на Windows может не заполнять inode и номер тома.
                    entry = _entry(root, path, path.lstat(), revisions=revisions)
                entries[relative] = entry
                if entry == DIRECTORY:
                    folders.append(path)
                if len(entries) > ENTRY_MAX:
                    raise Refused("too_large", "в проекте слишком много файлов для зеркала")
        if len(serial(entries)) > MANIFEST_MAX:
            raise Refused("too_large", "список файлов проекта слишком велик для зеркала")
        return {"entries": entries, "name": root.name}
    except OSError:
        raise Refused("busy", "не удалось прочитать все файлы проекта") from None


def read(root, reads):
    if not core.mirror_reads(reads, CHUNK):
        raise Refused("invalid")
    payload = []
    try:
        _standalone_git(root)
        for path, offset, count in reads:
            full = files._mutation_path(root, path)
            info = full.lstat()
            if _reparse(info) or not stat.S_ISREG(info.st_mode):
                raise Refused("outside")
            with full.open("rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise Refused("conflict", "файл изменился во время передачи")
                stream.seek(offset)
                data = stream.read(count)
            if len(data) != count:
                raise Refused("conflict", "размер файла изменился во время передачи")
            payload.append([path, offset, base64.b64encode(data).decode("ascii")])
    except (ValueError, TypeError):
        raise Refused("invalid") from None
    except OSError:
        raise Refused("busy", "не удалось прочитать файл проекта") from None
    return {"chunks": payload}


class Transfer:
    def __init__(self, destination, session, ticket):
        self.destination = destination
        self.session = session
        self.ticket = ticket
        # Windows — ACL папки назначения: файлы переносятся отсюда в зеркало вместе со своим ACL.
        self.temp = host.new_dir(destination.parent, ".studio-mirror-")
        self.incoming = self.temp / "files"
        self.incoming.mkdir()
        self.preserve = False

    def close(self):
        if not self.preserve:
            temp = files._mutation_path(self.temp.parent, self.temp.name)
            files._delete(self.temp.parent, temp)

    def write(self, chunks):
        # До первой записи проверен весь пакет. Имена хранилища не зависят от регистра ФС.
        for key, mode, offset, raw in core.mirror_chunks(chunks, CHUNK, files._parts, base64.b64decode):
            staged = self.incoming / key
            with open(staged, mode, opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
                if output.seek(0, os.SEEK_END) != offset:
                    raise Refused("conflict")
                output.write(raw)

    def apply(self, expected, updates, remove, exclude=(), *, patterns=()):
        dest = self.destination
        before = scan(dest, exclude, patterns=patterns)["entries"]
        if fingerprint(before) != expected:
            raise Refused("conflict", "зеркало изменилось — обновите сравнение")
        new_project = before is None
        root_info = None if new_project else dest.lstat()
        before = before or {}
        rules = core.MirrorRules(set(exclude), patterns, os.name == "nt")
        plan = rules.plan(before, updates, remove, files._parts, DIRECTORY, SKIPPED)
        staged = {}
        for path, key, mode in plan["files"]:
            entry = updates[path]
            candidate = self.incoming / key
            with candidate.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size != entry[2] or (
                        hashlib.file_digest(stream, "sha256").hexdigest() != entry[1]):
                    raise Refused("conflict", "содержимое файла изменилось во время передачи")
            if mode == "inherit":
                candidate.chmod(files._mutation_path(dest, path).lstat().st_mode & 0o777)
            elif mode == "create":
                candidate.chmod(0o700)
            staged[path] = candidate
        backup = self.temp / "previous"
        backup.mkdir()
        undo = []
        try:
            if new_project:
                host.private_dir(dest)
                root_info = dest.lstat()
                undo.append((dest, None, root_info))
            if not stat.S_ISDIR(root_info.st_mode) or _reparse(root_info):
                raise Refused("outside")
            for path in plan["removals"]:
                self._same_root(dest, root_info)
                self._save(dest, backup, before, path, undo)
            for path, save_old in plan["writes"]:
                entry = updates[path]
                self._same_root(dest, root_info)
                full = dest.joinpath(*files._parts(path))
                parent = full.parent
                if parent.resolve(strict=True) != parent or not parent.is_dir():
                    raise Refused("outside")
                if save_old:
                    self._save(dest, backup, before, path, undo)
                if _stat(full) is not None:
                    raise Refused("conflict", "в зеркале появился новый файл — обновите сравнение")
                if entry == DIRECTORY:
                    full.mkdir()
                elif entry[0] == "link":
                    if not _safe_link(dest, full, entry[1]):
                        raise Refused("outside")
                    full.symlink_to(entry[1], target_is_directory=bool(entry[3]))
                elif os.name == "nt":
                    os.rename(staged[path], full)  # На Windows rename отказывает, если путь уже появился.
                else:
                    os.link(staged[path], full)  # Создаёт имя атомарно и отказывает при существующем пути.
                undo.append((full, None, full.lstat()))
            _verify_links(dest, plan["links"])
        except BaseException:
            recovery = {}
            for full, saved, created in reversed(undo):
                try:
                    if full.parent.resolve(strict=True) != full.parent:
                        raise OSError
                    if saved is not None:
                        if _stat(full) is not None:
                            raise FileExistsError
                        os.rename(saved, full)
                    else:
                        info = full.lstat()
                        if stat.S_ISDIR(created.st_mode):
                            if not os.path.samestat(created, info):
                                raise OSError
                            full.rmdir()
                        elif _stamp(created) == _stamp(info):
                            full.unlink()
                        else:
                            raise OSError
                except OSError:
                    self.preserve = True
                    if saved is not None:
                        recovery[saved.name] = full.relative_to(dest).as_posix()
            if self.preserve:
                (self.temp / "recovery.json").write_bytes(serial({"project": dest.name, "files": recovery}))
                raise Refused("busy", "откат прерван локальными изменениями — прежние файлы сохранены в .studio-mirror-*") from None
            raise

    @staticmethod
    def _same_root(dest, info):
        current = dest.lstat()
        if _reparse(current) or not os.path.samestat(info, current) or dest.resolve(strict=True) != dest:
            raise Refused("conflict", "папка зеркала была заменена")

    @staticmethod
    def _save(dest, backup, before, path, undo):
        full = dest.joinpath(*files._parts(path))
        if full.parent.resolve(strict=True) != full.parent:
            raise Refused("outside")
        info = _stat(full)
        previous = before[path]
        if info is not None and previous[0] == "link":
            unchanged = stat.S_ISLNK(info.st_mode) and os.readlink(full) == previous[1]
            if os.name == "nt":
                unchanged = unchanged and bool(info.st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY) == bool(previous[3])
        else:
            unchanged = info is not None and _entry(dest, full, info) == previous
        if not unchanged:
            raise Refused("conflict", "зеркало изменилось — обновите сравнение")
        if before[path] == DIRECTORY and any(full.iterdir()):
            raise Refused("conflict", "в зеркале появились новые файлы — обновите сравнение")
        saved = backup / str(len(undo))
        os.rename(full, saved)
        undo.append((full, saved, None))


class Transfers:
    """Одна входящая передача на компьютер, только из открывшей её сессии."""

    def __init__(self):
        self.lock = threading.Lock()
        self.transfer = None
        self.timer = None
        self.deadline = 0.0

    @property
    def active(self):
        return self.timer is not None

    def _close(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.transfer:
            self.transfer.close()
            self.transfer = None

    def _expire(self):
        with self.lock:
            if self.timer is threading.current_thread():
                self.timer = None
                try:
                    if self.deadline > time.monotonic():
                        self._schedule()
                    else:
                        self._close()
                except OSError:
                    # На следующем запросе повторим уборку перед началом новой передачи.
                    pass

    def _schedule(self):
        timer = threading.Timer(max(0, self.deadline - time.monotonic()), self._expire)
        timer.daemon = True
        self.timer = timer
        timer.start()

    def _renew(self):
        self.deadline = time.monotonic() + 300
        if self.timer is None:
            self._schedule()

    def run(self, op, frame, config):
        with self.lock:
            try:
                session, ticket = frame["session"], frame["ticket"]
                if op == "mirror_begin":
                    if self.transfer and self.timer:
                        raise Refused("busy", "на компьютер уже передаётся зеркало")
                    self._close()
                    destination = target(config, frame["root"], frame["name"])
                    _standalone_git(destination)
                    self.transfer = Transfer(destination, session, ticket)
                    self._renew()
                else:
                    active = self.transfer
                    if not active or (active.session, active.ticket) != (session, ticket):
                        raise Refused("conflict", "передача зеркала прервана — повторите операцию")
                    if op == "mirror_chunk":
                        active.write(frame.get("chunks"))
                        self._renew()
                    elif op == "mirror_apply":
                        destination = target(config, frame["root"], frame["name"])
                        if destination != active.destination:
                            raise Refused("outside")
                        try:
                            active.apply(frame["expected"], frame.get("updates"), frame.get("remove"),
                                         frame.get("exclude") or (), patterns=frame.get("patterns") or ())
                        finally:
                            self._close()
                        result = {"pid": projects.project_id(config, destination.parent, destination.name)}
                        if frame.get("revisions"):
                            revisions = {}
                            for name, expected in frame["updates"].items():
                                if expected[0] != "file":
                                    continue
                                try:
                                    path = files._mutation_path(destination, name)
                                    entry = _entry(destination, path, path.lstat(), revisions=True)
                                    if entry[:4] == expected and len(entry) == 5 and entry[4] is not None:
                                        revisions[name] = entry[4]
                                except (OSError, Refused):
                                    continue
                            result["revisions"] = revisions
                        return result
                    elif op == "mirror_abort":
                        self._close()
            except (ValueError, TypeError, AttributeError, IndexError):
                raise Refused("invalid") from None
            except OSError:
                raise Refused("busy", "не удалось записать зеркало — проверьте диск и права доступа") from None
            return {}
