"""Синхронное чтение файлов чата в пуле сервера. Проверки доступа выполняет владелец запроса."""
from pathlib import Path


def dialog_file_read(path, limit):
    with Path(path).open("rb") as stream:
        return stream.read(limit)


def dialog_archive_check(paths):
    for path in paths:
        if not path.is_file():
            raise FileNotFoundError
        with path.open("rb") as stream:
            stream.read(1)


def dialog_pdf_result(path, code, maximum):
    if code or not path.is_file() or not 1024 <= path.stat().st_size <= maximum:
        raise ValueError("pdf")
    raw = dialog_file_read(path, maximum + 1)
    if not 1024 <= len(raw) <= maximum or not raw.startswith(b"%PDF-"):
        raise ValueError("pdf")
    return raw
