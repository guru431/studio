"""История чата DeepSeek Harness из файлов его сессий: у ACP DSH нет ни `session/load`, ни повтора событий.

Файл — `<DSH_HOME>/sessions/--<ключ каталога>--/<id>/session.v4.jsonl[.zstd]`: строка заголовка и события
`{"type", "seq", "time", "data"}`. Мост только читает: ничего не пишет и не создаёт. Читаются реплики человека
(`user/message` с `source.kind == "user"`), ответы (`assistant/message`: текст, мысли, вызовы инструментов) и итоги
вызовов (`tool/result`); подмешанный контекст и служебные записи пропускаются. Сообщения — той же формы, что у
`acp.normalize`; картинки — ссылками (`history_images.reference`), блоки с вложением — в `image_blocks`.
Журнала нет: причина отказа — только код `Unsupported.code`, без путей и текстов.
"""

import json
import os
import re
from pathlib import Path

from .native import core

# Поддерживаемые имена файлов сессии: версия формата 4, со сжатием (по умолчанию) и без.
FORMATS = ("session.v4.jsonl.zstd", "session.v4.jsonl")
VERSION = 4
READ_MAX = 64 * 1024 * 1024
CHUNK = 64 * 1024

SESSION_ID = re.compile(r"(?:session-)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
FILE_NAME = re.compile(r"session\.v(\d+)\.jsonl(\.zstd)?")


class Unsupported(Exception):
    """Историю прочитать нельзя: `code` — `format` (незнакомая версия или нет распаковщика), `corrupt`
    (файл повреждён), `too_large` (больше `READ_MAX`) или `cwd` (каталог сессии не сводится к проекту)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def revision(path):
    """Признак изменения файла для `metadata.HistoryIndex`."""
    info = Path(path).stat()
    return (info.st_mtime_ns, info.st_size)


def _zstd():
    """`(открыть(поток), класс ошибки)`: `compression.zstd` на Python 3.14+, иначе пакет `zstandard`."""
    try:
        import compression.zstd as zstd
        return zstd.ZstdFile, zstd.ZstdError
    except ImportError:
        pass
    try:
        import zstandard
    except ImportError:
        raise Unsupported("format") from None

    def open_stream(raw):
        return zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
    return open_stream, zstandard.ZstdError


def _lines(path):
    """Строки файла как `(байты, целая)`; чтение потоковое, больше `READ_MAX` распакованных байт — `too_large`.
    Оборванный хвост (запись DSH прервана) даёт последнюю строку с `целая == False`."""
    path = Path(path)
    if path.name not in FORMATS:
        raise Unsupported("format")
    if path.stat().st_size > READ_MAX:
        raise Unsupported("too_large")
    with path.open("rb") as raw:
        if path.name.endswith(".zstd"):
            open_stream, zstd_error = _zstd()
            stream = open_stream(raw)
        else:
            stream, zstd_error = raw, ()
        total, pending = 0, []
        try:
            while chunk := stream.read(CHUNK):
                total += len(chunk)
                if total > READ_MAX:
                    raise Unsupported("too_large")
                pieces = chunk.split(b"\n")
                if len(pieces) == 1:
                    pending.append(chunk)
                    continue
                pieces[0] = b"".join(pending) + pieces[0]
                for line in pieces[:-1]:
                    yield line, True
                pending = [pieces[-1]]
        except EOFError:
            pass                                   # оборванный последний кадр zstd: берём всё до него
        except zstd_error:
            raise Unsupported("corrupt") from None
        tail = b"".join(pending)
        if tail:
            yield tail, False


def _records(path, marks=None):
    """Записи файла: заголовок и события. Оборванная последняя строка отбрасывается, мусор внутри — `corrupt`.
    `marks` — байтовые метки видов: строки событий без них не разбираются (быстрый просмотр сведений сессии)."""
    first = True
    for line, whole in _lines(path):
        if not line.strip():
            continue
        if marks is not None and not first and not any(mark in line for mark in marks):
            continue
        first = False
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            if whole:
                raise Unsupported("corrupt") from None
            return
        if not isinstance(record, dict):
            raise Unsupported("corrupt")
        yield record


def _header(records):
    first = next(records, None)
    if first is None or first.get("type") != "session":
        raise Unsupported("corrupt")
    version = first.get("version")
    if type(version) is not int:
        raise Unsupported("corrupt")
    if version != VERSION:
        raise Unsupported("format")
    return first


def _same(a, b):
    """Тот же каталог: по написанию или по файловой системе (регистр macOS, ссылки)."""
    if os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b)):
        return True
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return False


def _session_file(root, folder):
    if folder.is_symlink() or not folder.is_dir() or folder.resolve() != folder or not folder.is_relative_to(root):
        return None
    found = [(int(m.group(1)), bool(m.group(2)), item) for item in folder.iterdir()
             if (m := FILE_NAME.fullmatch(item.name)) and item.is_file() and not item.is_symlink()]
    return max(found, key=lambda row: row[:2])[2] if found else None


def _file_header(path):
    records = _records(path)
    try:
        return _header(records)
    finally:
        records.close()


def project_sessions(home, project, limit):
    """Резервный список при пустом каталоге ACP. Папка хранения не доказывает принадлежность чата."""
    root = (Path(home) / "sessions").resolve()
    found, complete = {}, True
    if not root.is_dir():
        return [], True
    for key in root.iterdir():
        if not key.is_dir() or key.is_symlink() or key.resolve() != key:
            continue
        for folder in key.iterdir():
            if not SESSION_ID.fullmatch(folder.name):
                continue
            try:
                path = _session_file(root, folder)
                if not path:
                    continue
                header = _file_header(path)
                cwd = header.get("cwd")
                if (header.get("id") == folder.name and not header.get("delegationDepth")
                        and isinstance(cwd, str) and Path(cwd).is_absolute() and _same(cwd, str(project))):
                    found[folder.name] = path.stat().st_mtime_ns
            except (OSError, Unsupported, ValueError):
                complete = False
    targets = sorted(found, key=found.get, reverse=True)
    return [{"sessionId": target, "cwd": str(project)} for target in targets[:limit]], complete


def locate(home, project, session_id):
    """Файл истории сессии или None. Ищет только внутри `<home>/sessions`, id — по шаблону DSH (UUID, у сессий Web
    с `session-`); каталог ключа проекта не вычисляется, а проверяется `cwd` заголовка. Из файлов сессии берётся
    наибольшая версия формата — незнакомую `read` отклонит как `Unsupported("format")`. Сессия есть, но `cwd`
    заголовка не сводится к проекту — `Unsupported("cwd")`: история отвечает пояснением, а не «нет такого чата»."""
    mismatch = False
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        return None
    try:
        root = (Path(home) / "sessions").resolve()
        keys = sorted(root.iterdir())
    except OSError:
        return None
    for key in keys:
        try:
            path = _session_file(root, key / session_id)
        except OSError:
            continue
        if not path:
            continue
        try:
            cwd = _file_header(path).get("cwd")
        except (Unsupported, OSError):
            return path                            # формат или повреждение уточнит `read`
        if not isinstance(cwd, str) or not _same(cwd, str(project)):
            mismatch = True
            continue
        return path
    if mismatch:
        raise Unsupported("cwd")
    return None


def _events(path, parse, marks=None):
    """Проверяем заголовок до передачи потока событий ядру, в том числе при просмотре метаданных."""
    records = _records(path, marks)
    try:
        header = _header(records)
        return parse(header, records)
    except Unsupported:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise Unsupported("corrupt") from None
    finally:
        records.close()


def overview(path):
    """Название и время создания чата из заголовка и последнего события session/title."""
    return _events(path, core.deepseek_overview, (b"session/title",))


def recorded(path):
    """Последние настройки без возобновления сессии, контекст и расход ответа."""
    return _events(path, lambda _, records: core.deepseek_recorded(records),
                   (b"model/selection", b"request/context", b"assistant/message", b"permission/preset"))


def read(path, *, image_blocks=None):
    """Сообщения и ссылки на картинки. Байты вложений здесь не читаются."""
    return _events(path, lambda _, records: core.deepseek_history(records, image_blocks))
