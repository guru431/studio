"""Совместимость форматов локальных воркеров, без запуска внешнего конвертера."""
import json

import pytest

import office_preview
from studio_native import core, reference


def test_preview_preserves_request_indices_and_program_arguments():
    books = office_preview.BOOKS
    langs = office_preview.OCR_LANGS
    pairs = reference.office_pairs(office_preview.EXTENSIONS, books, langs)
    assert office_preview.PAIRS == pairs
    assert [ext for ext, target in pairs[:len(office_preview.EXTENSIONS)] if target == ".pdf"] == list(office_preview.EXTENSIONS)
    for source, target in pairs:
        paths = ("/usr/bin/soffice.bin", "file:///tmp/example/user", "/tmp/example/source" + source, "/tmp/example")
        plan = source, target, books, langs, paths
        assert core.office_commands(*plan) == reference.office_commands(*plan)


def test_document_protocol_preserves_binary_tail_and_filename_newlines():
    args = ("inspect", {"sheet": "Лист", "preview": True})
    files = [("one\nimage", b"\x00\n\xff"), ("два.xlsx", b"PK" * 75_000)]
    packet = core.document_packet("files", args, files)
    assert packet == reference.document_packet("files", args, files)
    header, data = packet.split(b"\n", 1)
    assert json.loads(header)[2] == [["one\nimage", 3], ["два.xlsx", 150_000]]
    assert data == files[0][1] + files[1][1]
    for mode, value in [("json", {"data": ["тест"]}), ("pdf", "файл"), ("error", ["ошибка", 413]), ("bytes", None)]:
        response = json.dumps([mode, value]).encode() + b"\n" + data
        assert core.document_reply(response) == reference.document_reply(response)
    with pytest.raises(ValueError):
        core.document_reply(b'["json", null]')
