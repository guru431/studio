"""Проверка форматов локальных воркеров, без запуска внешнего конвертера."""
import json

import pytest

import office_preview
from studio_native import core


def test_preview_preserves_request_indices_and_program_arguments(golden):
    books = office_preview.BOOKS
    langs = office_preview.OCR_LANGS
    pairs = golden.check("office_pairs", office_preview.PAIRS)
    assert [ext for ext, target in pairs[:len(office_preview.EXTENSIONS)] if target == ".pdf"] == list(office_preview.EXTENSIONS)
    for source, target in pairs:
        paths = ("/usr/bin/soffice.bin", "file:///tmp/example/user", "/tmp/example/source" + source, "/tmp/example")
        plan = source, target, books, langs, paths
        golden.check("office_commands", core.office_commands(*plan))


def test_document_protocol_preserves_binary_tail_and_filename_newlines(golden):
    args = ("inspect", {"sheet": "Лист", "preview": True})
    files = [("one\nimage", b"\x00\n\xff"), ("два.xlsx", b"PK" * 75_000)]
    packet = core.document_packet("files", args, files)
    golden.check("document_packet", packet)
    header, data = packet.split(b"\n", 1)
    assert json.loads(header)[2] == [["one\nimage", 3], ["два.xlsx", 150_000]]
    assert data == files[0][1] + files[1][1]
    for mode, value in [("json", {"data": ["тест"]}), ("pdf", "файл"), ("error", ["ошибка", 413]), ("bytes", None)]:
        response = json.dumps([mode, value]).encode() + b"\n" + data
        golden.check("document_reply", core.document_reply(response))
    with pytest.raises(ValueError):
        core.document_reply(b'["json", null]')
