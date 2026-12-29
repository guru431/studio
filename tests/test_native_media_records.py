"""Пакеты очистки и ограничения при подготовке архивов и публикации медиа."""
from pathlib import PurePosixPath

import pytest

from studio_native import core


def test_storage_and_orphans_include_only_finished_writes(golden):
    rows = [{"id": name, "user_id": i, "rel_path": f"{i}/{name}"} for i, name in enumerate("abc", 1)]
    assert core.media_storage_path(8, "mime", "id", 1704067200, {"mime": ".pdf"}) == ('id', 'u8/2024/01/id.pdf')
    assert core.media_storage_path(8, "other", "x", 1704067199, {}) == ('x', 'u8/2023/12/x.bin')
    assert core.media_purge_values(8, [("x", "a"), ("y", "b")], lambda: 5) == [('x', 8, 'a', 5), ('y', 8, 'b', 5)]
    for saving in ([], ["b"], ["a", "b", "c"]):
        for uid in (0, 1, None):
            golden(core.media_waiting_filter, uid, saving)
        queued, ids, files = golden(core.media_orphan_batch, rows, set(saving), lambda: 3)
        assert [x[0] for x in queued] == [x[0] for x in ids] == [x[0] for x in files]
        assert not {x[0] for x in queued}.intersection(saving)


def test_archives_keep_per_user_order_and_every_reference(golden):
    rows = [{"id": "a", "download_name": "A.jpg", "created": 8, "rel_path": "one/file"},
            {"id": "b", "download_name": "a.jpg", "created": 9, "rel_path": "one/file"}]
    _, assets = golden(core.media_archive_entries, rows, PurePosixPath("root"))
    assert assets == {PurePosixPath("root/one/file"): ["a", "b"]}

    def run(api):
        archives = {}
        for n, owner in enumerate((1, 2, 1, 1), 1):
            api.media_archive_create(archives, owner, str(n), rows, n, 2)
        assert tuple(archives) == ("2", "3", "4")
        assert api.media_archive_get(archives, 1, "2", 3, 5) is None
        assert api.media_archive_get(archives, 1, "3", 8, 5) == ["a", "b"]
        assert api.media_archive_get(archives, 1, "3", 9, 5) is None
        api.media_archive_expire(archives, 8, 5)
        return archives

    assert run(core) == {'3': (1, ['a', 'b'], 3), '4': (1, ['a', 'b'], 4)}


def test_library_publication_selection_and_rollback(golden):
    entries = {"a": {"size": 0}, "b": {"size": None}, "c": {"size": 3}}
    assert core.library_unpublished(entries, {"a"}) == ["c"]
    for folder in (True, False):
        item = "b" if folder else "a"
        assert core.library_item(entries, item, folder) is entries[item]
        with pytest.raises(KeyError) as error:
            core.library_item(entries, item, not folder)
        assert error.value.args == (item,)
    for existing in ([], ["a"], ["b", "unknown"]):
        golden(core.library_committed, existing, entries)
    for destination in ("  a/b ", ".hidden", "a\\b"):
        for legacy in (True, False):
            golden(core.library_destination, {"owner": 1, "kind": "edit", "destination": destination}, legacy)
    golden(core.library_transfers, {0: ("tmp0", 2), 1: ("tmp1", 3)}, PurePosixPath("library"), ["a", "b"], [1, 0])
