"""Сравнение пакетов по всем членам, включая стили, связи и индексы таблиц."""
from io import BytesIO
from zipfile import ZipFile, is_zipfile

import pytest

import exports
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _contents(raw):
    if not is_zipfile(BytesIO(raw)):
        return raw
    with ZipFile(BytesIO(raw)) as archive:
        return [(m.filename, m.compress_type, archive.read(m)) for m in archive.infolist()]


def test_document_packages():
    cases = [
        ("transcript_docx", ([{"speaker": "One", "start": 2, "text": "Hi"}], "Тема", "en", exports.ENGLISH,
                             exports.server_word)),
        ("text_docx", ("# Тема\n\n1. Первый\n2. Второй", "Документ", True, False)),
        ("pairs_docx", ([("A & B", "Ответ")], "Текст", ("A", "B"), False, (False, True))),
    ]
    for function, args in cases:
        assert _contents(getattr(core, function)(*args)) == _contents(getattr(reference, function)(*args))


def test_download_selection():
    page = {"n": 2, "state": "done", "text": "Заголовок\n\n| До | После |\n| --- | --- |\n| 1 | 2 |"}
    assert len(reference.scan_tables([page])) == 1

    def individual(module):
        grids = module.scan_tables([page])
        docx = module.scan_docx([page], "Скан", "ru", exports.ENGLISH, exports.server_word)
        text = module.scan_pages_text([page], "ru", exports.ENGLISH, exports.server_word, False)
        workbook = module.scan_workbook(grids, "Таблица {}", None, False)
        csv_file = module.scan_csv(grids, "Документ", None, False)
        return (_contents(docx), text, _contents(workbook), csv_file)

    assert individual(core) == individual(reference)
    for rows in ([page], [page, dict(page, n=5)], [dict(page, state="blank")]):
        for kind in ("txt", "md", "docx", "xlsx", "csv"):
            def result(module):
                output = module.scan_download(rows, "Скан", kind, "en", exports.ENGLISH, exports.server_word, "Table {}")
                return output if output is None else (_contents(output[0]), output[1])
            assert result(core) == result(reference)
        assert core.scan_tables(rows) == reference.scan_tables(rows)
