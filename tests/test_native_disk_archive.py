"""Порядок обхода WebDAV, ограничения до выдачи ссылки, времена ZIP."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from studio_native import core


def test_transfer_fields_and_size(golden):
    batch = {"a": {"path": "root/Ф/файл", "size": 0}, "b": {"path": "root/Ф", "size": None},
             "c": {"path": "root/А", "size": 5}, "d": {"path": "root/Д", "size": None}}
    assert [r["path"] for r in golden(core.disk_export, batch, "root/Ф")] == ["Д", "Ф", "А", "Ф/файл"]
    for status in (401, 403, 404, 405, 412, 413, 507, 500):
        golden(core.disk_failure, status)
    for value in (None, "0", "000001", "4096"):
        golden(core.disk_upload_length, value, 4096)
    for value in ("", "2.0", " 20", "١", "+" + "1" * 10, "0" * 21):
        with pytest.raises(ValueError, match="input"):
            core.disk_upload_length(value, 4096)
    with pytest.raises(ValueError, match="size"):
        core.disk_upload_length("9" * 20, 4096)
    for url in ("http://EXAMPLE.ORG/i/код/?test", "https://example.org/d/file", "/d/token", "http://[",
                "https://example.org/d/file//", "https://other.example.org/i/file", "https://example.org/d/a\x1fb"):
        golden(core.disk_link, url, {"example.org"})


def test_archive_tree_with_known_unknown_and_excess_sizes():
    folder = SimpleNamespace(path="dir", folder=True)
    file = SimpleNamespace(path="file", folder=False)
    top = core.disk_selection(("top",), [folder, file], 100)
    assert top == [(('top', 'dir'), True), (('top', 'file'), False)]
    with pytest.raises(ValueError, match="input"):
        core.disk_selection(("top",), [file, file], 100)
    with pytest.raises(ValueError, match="path"):
        core.disk_selection(("top",), [folder], 6)
    children = [dict(name="sub", kind="folder", size=None), dict(name="А", kind="file", size=None)]
    for maximum, depth, budget, outcome in ((5, 3, 10, None), (4, 3, 10, "count"), (5, 2, 10, "count"),
                                            (5, 3, 9, "size")):
        plan = core.DiskArchive(top, [dict(name="file", size=6)], 1, maximum, depth, budget, 100)
        assert plan.next_folder([]) == ("top", "dir")
        assert plan.next_folder(children) == ("top", "dir", "sub")
        docs = [dict(name="doc", kind="file", size=4)]
        if outcome:
            with pytest.raises(ValueError, match=outcome):
                plan.next_folder(docs)
        else:
            assert plan.next_folder(docs) is None
            assert plan.plan == [(("top", "dir"), True), (("top", "dir", "sub"), True),
                                 (("top", "dir", "sub", "doc"), False), (("top", "dir", "А"), False),
                                 (("top", "file"), False)]


def test_local_archive_fields(golden):
    valid = "abcdef01" * 4
    for ids in ([], [valid.upper()], [valid] * 4, [valid, "f" * 32], [valid, "x" * 32], [valid * 2]):
        golden(core.archive_ids, ids, 1)
    zone = timezone(timedelta(hours=3))
    for year in (1979, 1980, 2026, 2107, 2108):
        golden(core.zip_time, datetime(year, 1, 1, 15, 20, 31, tzinfo=zone).timestamp(), zone)
