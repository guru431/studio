"""Пути внутри проекта и файлы (протокол §4, §6): список папки, чтение, raw, правка."""

import base64
import ctypes
import errno
import hashlib
import logging
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

from . import host, limits, store
from .errors import Refused

log = logging.getLogger(__name__)

# Запреты имён NTFS/Win32 (устройства, `: * ? " < > |`, точка или пробел в конце) — только на Windows: на Linux
# и macOS `aux.c`, `What?.md` и `2026-11-20T10:11:12.log` — обычные файлы. `\` запрещён везде, как и сервером
# (`claude_code.check_path`): разделитель частей протокола — только `/`.
WINDOWS = os.name == "nt"
# Имена устройств Windows — по части пути, с любым расширением. Сверх брифа: CONIN$, CONOUT$, COM¹²³ и
# LPT¹²³ и пробелы перед точкой («NUL .txt») — Win32 считает их устройствами так же.
DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³]) *(?:\..*)?", re.IGNORECASE)
# Знаки, которых не бывает в имени Windows: разделитель, поток (ADS), подстановки, кавычка, труба.
BAD_CHARS = set('\\:*?"<>|')
_upload_folders = set()

TOO_BIG_TEXT = "файл больше 2 МиБ"
TOO_BIG_RAW = "файл больше 10 МиБ"
NO_FILE = "нет такого файла"
NO_DIR = "нет такой папки"
READ_ONLY = "файл только для чтения"
NO_ACCESS = "нет прав на изменение файла или папки"
NO_READ_ACCESS = "нет доступа к файлу для чтения — проверьте права и не занят ли файл"
FILE_BUSY = "файл занят другой программой — закройте его и повторите операцию"
# Атрибуты, что `SetFileAttributesW` умеет ставить (без READONLY: такой файл не правится).
KEEP_ATTRIBUTES = (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_ARCHIVE
                   | stat.FILE_ATTRIBUTE_NOT_CONTENT_INDEXED | stat.FILE_ATTRIBUTE_OFFLINE
                   | stat.FILE_ATTRIBUTE_TEMPORARY)


def _parts(path: str) -> list[str]:
    """Части пути через `/`; вид неверный — `invalid`. К диску не обращается."""
    if not isinstance(path, str) or len(path) > limits.PATH_MAX:
        raise Refused("invalid")
    if path == "":
        return []
    bad = BAD_CHARS if WINDOWS else "\\"
    for c in path:
        n = ord(c)
        if n < 32 or n == 127 or 0xD800 <= n <= 0xDFFF or c in bad:
            raise Refused("invalid")
    parts = path.split("/")
    for p in parts:
        if p in ("", ".", "..") or p.casefold() in _upload_folders or WINDOWS and (p[-1] in ". " or DEVICE.fullmatch(p)):
            raise Refused("invalid")
    return parts


def inside(root: str, real: str) -> bool:
    """Настоящий путь `real` — сам `root` или внутри него (оба — после realpath)."""
    r, p = os.path.normcase(root), os.path.normcase(real)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def resolve(project: Path, path: str) -> Path:
    """Настоящий путь `path` в проекте: вид неверный — `invalid` (до диска), вне проекта — `outside`."""
    parts = _parts(path)
    root = os.path.realpath(project)
    real = os.path.realpath(os.path.join(root, *parts))
    if not inside(root, real):
        raise Refused("outside")
    return Path(real)


def version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mutation_path(project: Path, path: str) -> Path:
    """Изменения — только ниже корня и без переходов через ссылки/junction."""
    parts = _parts(path)
    if not parts:
        raise Refused("invalid", "корень проекта изменять нельзя")
    root = Path(os.path.realpath(project))
    target = root
    for index, part in enumerate(parts):
        target = target / part
        try:
            info = target.lstat()
        except FileNotFoundError:
            if index != len(parts) - 1:
                raise Refused("not_found", NO_DIR) from None
            break
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise Refused("outside", "операции через ссылки и junction запрещены")
    # Повторная проверка настоящего абсолютного пути непосредственно перед изменением.
    if not inside(str(root), os.path.realpath(target)):
        raise Refused("outside")
    return target


def _delete(project: Path, source: Path) -> None:
    """Подтверждённое удаление: один повтор для ReadOnly, без изменения ACL и переходов через ссылки."""
    root = Path(os.path.realpath(project))

    def retry(function, path, error):
        if (not isinstance(error, PermissionError) or getattr(error, "winerror", None) != 5
                or function not in (os.unlink, os.rmdir)):
            raise error
        target = _mutation_path(root, Path(path).relative_to(root).as_posix())
        before = target.lstat()
        if not before.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
            raise error
        os.chmod(target, stat.S_IWRITE)  # Windows меняет только ReadOnly, остальные атрибуты сохраняются.
        try:
            target = _mutation_path(root, target.relative_to(root).as_posix())
            function(target)
        except (OSError, Refused):
            try:
                current = _mutation_path(root, target.relative_to(root).as_posix())
                if os.path.samestat(before, current.lstat()):
                    os.chmod(current, stat.S_IREAD)
            except (OSError, Refused):
                log.warning("удаление: не удалось восстановить атрибут только чтения")
            raise

    if source.is_dir():
        # Python на Windows не обходит вложенные junction при rmtree.
        if sys.version_info >= (3, 12):
            shutil.rmtree(source, onexc=retry)
        else:
            shutil.rmtree(source, onerror=lambda function, path, error: retry(function, path, error[1]))
    else:
        try:
            os.unlink(source)
        except OSError as error:
            retry(os.unlink, source, error)


def operate(project: Path, operation: str, path: str, destination: str | None = None) -> dict:
    """Создание, перенос/переименование и удаление; существующее назначение не затирается."""
    if operation not in ("create_file", "create_dir", "move", "delete"):
        raise Refused("invalid")
    if (operation == "move") != (destination is not None):
        raise Refused("invalid")
    try:
        source = _mutation_path(project, path)
        if operation == "create_file":
            with source.open("xb"):
                pass
        elif operation == "create_dir":
            source.mkdir()
        elif operation == "move":
            target = _mutation_path(project, destination)
            if not source.exists():
                raise Refused("not_found", NO_FILE)
            old, new = os.path.normcase(str(source)), os.path.normcase(str(target))
            if source.is_dir() and new.startswith(old + os.sep):
                raise Refused("invalid", "нельзя переместить папку внутрь самой себя")
            case_only = (host.MACOS and str(source) != str(target) and old.casefold() == new.casefold()
                         and target.exists() and os.path.samefile(source, target))
            if target.exists() and not case_only and (old != new or str(source) == str(target)):
                raise Refused("exists", "файл или папка с таким именем уже существует")
            host.rename(source, target)
        else:
            _delete(project, source)
    except FileExistsError:
        raise Refused("exists", "файл или папка с таким именем уже существует") from None
    except (FileNotFoundError, NotADirectoryError):
        raise Refused("not_found", "файл или папка не найдены") from None
    except OSError as error:
        if getattr(error, "winerror", None) in (32, 33):
            raise Refused("busy", FILE_BUSY) from None
        if isinstance(error, PermissionError):
            raise Refused("read_only", NO_ACCESS) from None
        raise Refused("busy", "операция не завершена — проверьте доступ к файлам и обновите дерево") from None
    return {}


def list_dir(project: Path, path: str) -> dict:
    """Папки, затем файлы, по имени; записи, ведущие наружу или без stat, пропускаются."""
    target = resolve(project, path)
    if not target.is_dir():
        raise Refused("not_found", NO_DIR)
    root = os.path.realpath(project)
    items = []
    with os.scandir(target) as it:
        for e in it:
            if e.name.casefold() in _upload_folders:
                continue
            try:
                real = os.path.realpath(e.path)
                if not inside(root, real):
                    continue
                st = os.stat(real)
            except OSError:
                continue
            is_dir = stat.S_ISDIR(st.st_mode)
            created = getattr(st, "st_birthtime", st.st_ctime if os.name == "nt" else None)
            items.append({"name": e.name, "dir": is_dir, "size": 0 if is_dir else st.st_size,
                          "created": int(created) if created is not None else None,
                          "modified": int(st.st_mtime)})
    items.sort(key=lambda i: (not i["dir"], i["name"].casefold(), i["name"]))
    if len(items) > limits.FILES_MAX:
        return {"items": items[:limits.FILES_MAX], "truncated": True}
    return {"items": items}


def _read(project: Path, path: str, limit: int, words: str) -> tuple[Path, bytes]:
    """Байты файла: нет файла — `not_found`; больше `limit` — `too_large` по stat до чтения."""
    p = resolve(project, path)
    try:
        st = os.stat(p)
    except PermissionError:
        raise Refused("file_access", NO_READ_ACCESS) from None
    except OSError:
        raise Refused("not_found", NO_FILE) from None
    if not stat.S_ISREG(st.st_mode):
        raise Refused("not_found", NO_FILE)
    if st.st_size > limit:
        raise Refused("too_large", words)
    try:
        with p.open("rb") as f:
            data = f.read(limit + 1)  # файл мог вырасти после stat
    except PermissionError:
        raise Refused("file_access", NO_READ_ACCESS) from None
    except (FileNotFoundError, IsADirectoryError):
        raise Refused("not_found", NO_FILE) from None
    if len(data) > limit:
        raise Refused("too_large", words)
    return p, data


def _text(data: bytes) -> str:
    """UTF-8 без NUL, BOM остаётся в тексте; иначе `binary`."""
    if b"\0" in data:
        raise Refused("binary")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("binary") from None


def read_text(project: Path, path: str) -> dict:
    _, data = _read(project, path, limits.TEXT_MAX, TOO_BIG_TEXT)
    return {"text": _text(data), "version": version(data)}


def _snapshot(info: os.stat_result) -> str:
    fields = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return version(repr(fields).encode("ascii"))


def read_part(project: Path, path: str, offset: int, expected: str | None) -> dict:
    """Часть файла для просмотра. Метка снимка обнаруживает запись и замену файла между частями."""
    p = resolve(project, path)
    changed = "Файл изменился во время чтения. Откройте его снова"
    try:
        info = p.stat()
        if not stat.S_ISREG(info.st_mode):
            raise Refused("not_found", NO_FILE)
        with p.open("rb") as source:
            # На Windows stat и fstat могут по-разному заполнять st_ctime_ns.
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise Refused("not_found", NO_FILE)
            snapshot = _snapshot(info)
            if expected is not None and expected != snapshot:
                raise Refused("conflict", changed)
            size = info.st_size
            if size > limits.FILE_PREVIEW_MAX:
                raise Refused("too_large", "файл больше 50 МиБ")
            if offset > size:
                raise Refused("invalid")
            count = min(size - offset, limits.FILE_PREVIEW_CHUNK)
            source.seek(offset)
            data = source.read(count)
            if len(data) != count or _snapshot(os.fstat(source.fileno())) != snapshot:
                raise Refused("conflict", changed)
    except PermissionError:
        raise Refused("file_access", NO_READ_ACCESS) from None
    except OSError:
        raise Refused("not_found", NO_FILE) from None
    return {"data": base64.b64encode(data).decode("ascii"), "size": size, "snapshot": snapshot}


def read_raw(project: Path, path: str) -> dict:
    _, data = _read(project, path, limits.RAW_MAX, TOO_BIG_RAW)
    return {"data": base64.b64encode(data).decode("ascii"), "size": len(data), "version": version(data)}


def save_text(project: Path, path: str, text: str, ver: str) -> dict:
    """Только существующий текстовый файл и только при том же `version`; байты — UTF-8 текста как есть.

    «Только чтение» — отказ до записи; скрытый, системный и прочие атрибуты прежнего файла — новому (запись идёт
    временным файлом и `os.replace`, новый файл получил бы атрибуты по умолчанию)."""
    p, data = _read(project, path, limits.TEXT_MAX, TOO_BIG_TEXT)
    _text(data)
    now = version(data)
    if ver != now:
        raise Refused("conflict", version=now)
    try:
        new = text.encode("utf-8")
    except UnicodeEncodeError:  # одинокий суррогат из JSON
        raise Refused("invalid") from None
    if len(new) > limits.TEXT_MAX:
        raise Refused("too_large", TOO_BIG_TEXT)
    _overwrite(p, new)
    return {"version": version(new)}


def _overwrite(p: Path, new: bytes) -> None:
    """Замена байтов существующего файла целиком; «только чтение» — отказ до записи, атрибуты прежнего — новому."""
    before = os.stat(p)
    attrs = getattr(before, "st_file_attributes", 0)
    if attrs & stat.FILE_ATTRIBUTE_READONLY or os.name != "nt" and not before.st_mode & 0o222:
        raise Refused("read_only", READ_ONLY)
    if os.name != "nt":
        store.write_atomic(p, new, mode=stat.S_IMODE(before.st_mode))
        return
    store.write_atomic(p, new)
    keep = attrs & KEEP_ATTRIBUTES
    if not ctypes.windll.kernel32.SetFileAttributesW(str(p), keep or stat.FILE_ATTRIBUTE_NORMAL):
        log.warning("правка: атрибуты файла не перенесены")


class Incoming:
    """Временная папка на томе назначения. Итоговое имя появляется только после последней части."""

    def __init__(self, project, path):
        target = _mutation_path(project, path)
        # Пробуем вынести пустую папку за пределы проекта до приёма данных. Отдельная точка
        # монтирования или закрытый родитель оставляют её рядом с файлом на нужном томе.
        self.folder = host.new_dir(target.parent, ".studio-upload-")
        sibling = project.parent / self.folder.name
        try:
            host.rename(self.folder, sibling)
        except OSError:
            pass
        else:
            self.folder = sibling
        self.file = self.folder / "content"
        try:
            self.identity = self.folder.lstat()
            self.stream = self.file.open("xb")
        except OSError:
            self.folder.rmdir()
            raise
        self.original = self.file.lstat()
        _upload_folders.add(self.folder.name.casefold())
        self.total = 0

    def close(self):
        try:
            self.stream.close()
            if self._same_folder():
                if self.file.exists() and os.path.samestat(self.original, self.file.lstat()):
                    self.file.unlink()
                self.folder.rmdir()
        except OSError as error:
            log.warning("загрузка: очистка временной папки: %s", type(error).__name__)
        finally:
            _upload_folders.discard(self.folder.name.casefold())

    def _same_folder(self):
        return self.folder.resolve() == self.folder and os.path.samestat(self.identity, self.folder.lstat())

    def write(self, project: Path, path: str, data: str, offset: int, total: int) -> bool:
        target = _mutation_path(project, path)
        if os.path.lexists(target):
            raise Refused("exists", "файл или папка с таким именем уже существует")
        try:
            part = base64.b64decode(data, validate=True)
        except (TypeError, ValueError):
            raise Refused("invalid") from None
        if (not part or len(part) > limits.RAW_MAX or self.stream.tell() != offset
                or offset + len(part) > total or self.total not in (0, total)):
            raise Refused("invalid")
        self.total = total
        self.stream.write(part)
        if self.stream.tell() < total:
            return False
        return True

    def publish(self, project, path):
        self.stream.close()
        target = _mutation_path(project, path)
        if not self._same_folder() or not os.path.samestat(self.original, self.file.lstat()):
            raise Refused("outside")
        try:
            host.rename(self.file, target)
        except OSError as exc:
            if WINDOWS or exc.errno not in (errno.ENOTSUP, errno.ENOSYS, errno.EINVAL):
                raise
            os.link(self.file, target)


def upload(project: Path, path: str, data: str, replace: bool) -> dict:
    """Файл с устройства пользователя (0.47.0): байты base64 до `limits.RAW_MAX`, путь — как у `operate` (ниже корня,
    без ссылок и junction, родитель существует). Без `replace` имя занято — `exists`, ничего не затирается;
    `replace` (подтверждено на странице) заменяет существующий обычный файл целиком, папку — нет."""
    try:
        raw = base64.b64decode(data, validate=True)
    except (TypeError, ValueError):
        raise Refused("invalid") from None
    if len(raw) > limits.RAW_MAX:
        raise Refused("too_large", TOO_BIG_RAW)
    try:
        target = _mutation_path(project, path)
        if replace and os.path.lexists(target):
            if not stat.S_ISREG(os.lstat(target).st_mode):
                raise Refused("exists", "папка с таким именем уже существует")
            _overwrite(target, raw)
        else:
            created = False
            try:
                with target.open("xb") as output:           # исключительное создание: успели занять имя — exists
                    created = True
                    output.write(raw)
            except BaseException:
                if created:
                    target.unlink(missing_ok=True)          # недописанный файл не остаётся
                raise
    except FileExistsError:
        raise Refused("exists", "файл или папка с таким именем уже существует") from None
    except (FileNotFoundError, NotADirectoryError):
        raise Refused("not_found", NO_DIR) from None
    except OSError as error:
        if getattr(error, "winerror", None) in (32, 33):
            raise Refused("busy", FILE_BUSY) from None
        if isinstance(error, PermissionError):
            raise Refused("read_only", NO_ACCESS) from None
        raise Refused("busy", "операция не завершена — проверьте доступ к файлам и обновите дерево") from None
    return {"version": version(raw)}
