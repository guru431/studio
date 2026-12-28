"""Проверки пакета до выдачи проекта, формы Word, таблицы и ограничения конвертера."""
from io import BytesIO
import struct
from zipfile import ZipFile

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_collection_checks_without_zip_round_trip():
    original = [("Папка\\one.txt", b"one"), ("two", b"two")]
    limits = (2, 8, 6)
    _same("office_checked_collection", original, "files", limits, ValueError)
    for api in (core, reference):
        for entries in ([], [("../f", b"")], [("Ф", b"a"), ("ф", b"b")], [("x", b"a"*9)], [("x", b"a"*7)]):
            with pytest.raises(ValueError):
                api.office_checked_collection(entries, "", limits, ValueError)
        with pytest.raises(struct.error):
            api.office_checked_collection([("я" * 32768, b"x")], "", limits, ValueError)
        with ZipFile(BytesIO(api.office_zip(original, 2, 8, ValueError))) as source:
            with ZipFile(BytesIO(api.office_zip_copy(source))) as target:
                assert target.namelist() == ["Папка/one.txt", "two"]
                assert target.read("Папка/one.txt") == b"one"
            with ZipFile(BytesIO(api.office_zip_edit(source, ".docx", False, None, ""))) as target:
                assert target.read("two") == b"two"


def test_file_dialog_operations():
    def fill(template, fields, *, preview=False):
        return ["one"] if preview else fields["one"].encode()

    def compare(first, second):
        return b"document", 2, [[first, second]]

    for flag in (True, False):
        _same("file_template", b"doc", "one=первый", {"preview": flag}, fill, ValueError)
        _same("file_comparison", "a", "b", {"summary": flag}, compare, lambda items: {"items": items})
    _same("office_tab_names", ".tsv", b"raw", None)
    _same("office_table_entries", [("A", 1, ["Name"]), ("A", 2, ["First"])], 10, ValueError)
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.file_searchable(".txt", b"invalid", None, 50, ValueError)


def test_preview_builds_fixed_sandbox_and_one_restart():
    def run(api):
        rename, output, dest, steps = api.office_execution(
            ".docx", ".pdf", (), {}, ("office", "file:///profile", "input.docx", "temp"),
            ("python", "sandbox", 100, 81))
        command = steps.current()
        assert command[:7] == ("python", "sandbox", "temp", "--document", "/usr/bin/prlimit", "--fsize=100", "--")
        assert steps.complete(81) and steps.current() == command and not steps.complete(81)
        return rename, output, dest, command

    assert run(core) == run(reference)
