"""Проверка архива и копирования истории."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core


def test_file_lists_stats_and_version_order(golden):
    for by in ("model", "project"):
        golden(core.dialog_stats_queries, 1, by, 10, 4, " FROM p", "1")
    golden(core.dialog_budget_query, 1, 0, 10)
    golden(core.dialog_file_queries, "chat")
    golden(core.dialog_version_queries, "chat", 1, 25)
    golden(core.dialog_archive_queries, "chat", 1)
    assert core.dialog_archive_ready([("missing", None), ("exists", "path")]) is True
    assert core.dialog_archive_missing(["test", "файл🙂"]) == b'test\n\xd1\x84\xd0\xb0\xd0\xb9\xd0\xbb\xf0\x9f\x99\x82\n'


def test_partial_file_integrity_and_transfer_budget(golden):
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

    golden.check("run", list(run(core)))


def test_draft_fork_and_project_file_commands(golden):
    for args in ((None, None), ({"first": "a", "second": "b"}, None), ("chat", (3., 1))):
        golden(core.dialog_copy_queries, ("title", "id_2"), *args)
    assert core.dialog_copy_ids([dict(id="abc")], lambda: Record(hex="new")) == {'abc': 'new'}
    for master in (None, "file"):
        golden(core.project_file_write, "i", 1, "p", None, "Straße", 2., (master, "chat", 1.))
    with pytest.raises(ValueError):
        core.dialog_copy_queries(("bad field",), None, None)


def test_printability_and_standard_page(golden):
    for tokens in ([], [Record(type="html_block", content="ok")], [Record(type="other", content="ok")]):
        golden(core.dialog_printable, tokens, "ok")

    def page(api):
        default = Record(font=Record(), paragraph_format=Record())
        doc = Record(core_properties=Record(), sections=[Record()], styles={"Normal": default})
        api.dialog_word_setup(doc, "title", int, int)
        return doc

    golden.check("page", page(core))
