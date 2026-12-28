"""Совместимость архива и копирования истории с эталоном."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_file_lists_stats_and_version_order():
    for by in ("model", "project"):
        same("dialog_stats_queries", 1, by, 10, 4, " FROM p", "1")
    same("dialog_budget_query", 1, 0, 10)
    same("dialog_file_queries", "chat")
    same("dialog_version_queries", "chat", 1, 25)
    same("dialog_archive_queries", "chat", 1)
    same("dialog_archive_ready", [("missing", None), ("exists", "path")])
    same("dialog_archive_missing", ["test", "файл🙂"])


def test_partial_file_integrity_and_transfer_budget():
    chunks = [b"abc", b"xyz"]
    digests = [core.sha256_bytes(data) for data in chunks]
    root = core.sha256_hex(b"".join(digests))

    def run(api):
        item = {"offset": 0, "busy": False, "hashes": []}
        for digest, end, expected in ((digests[0], 2, root), (None, 2, root), (digests[1], 5, "invalid"), (None, 5, root)):
            yield api.project_block_finish(item, digest, end, 6, expected), item["busy"], item["offset"], list(item["hashes"])
        for room, active in ((5, True), (6, True), (8, False)):
            transfer = api.ArchiveTransfer(room)
            for block in chunks:
                yield transfer.append(block, lambda: active), transfer.crc, transfer.size

    assert list(run(core)) == list(run(reference))


def test_draft_fork_and_project_file_commands():
    for args in ((None, None), ({"first": "a", "second": "b"}, None), ("chat", (3., 1))):
        same("dialog_copy_queries", ("title", "id_2"), *args)
    same("dialog_copy_ids", [dict(id="abc")], lambda: Record(hex="new"))
    for master in (None, "file"):
        same("project_file_write", "i", 1, "p", None, "Straße", 2., (master, "chat", 1.))
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.dialog_copy_queries(("bad field",), None, None)


def test_printability_and_standard_page():
    for tokens in ([], [Record(type="html_block", content="ok")], [Record(type="other", content="ok")]):
        same("dialog_printable", tokens, "ok")

    def page(api):
        default = Record(font=Record(), paragraph_format=Record())
        doc = Record(core_properties=Record(), sections=[Record()], styles={"Normal": default})
        api.dialog_word_setup(doc, "title", int, int)
        return doc

    assert page(core) == page(reference)
