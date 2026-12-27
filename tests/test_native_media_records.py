"""Пакеты очистки и ограничения при подготовке архивов и публикации медиа."""
from pathlib import PurePosixPath

import pytest

from studio_native import core, reference


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args)
    return result


def test_storage_and_orphans_include_only_finished_writes():
    rows = [{"id": name, "user_id": i, "rel_path": f"{i}/{name}"} for i, name in enumerate("abc", 1)]
    same("media_storage_path", 8, "mime", "id", 1704067200, {"mime": ".pdf"})
    same("media_storage_path", 8, "other", "x", 1704067199, {})
    same("media_purge_values", 8, [("x", "a"), ("y", "b")], lambda: 5)
    for saving in ([], ["b"], ["a", "b", "c"]):
        for uid in (0, 1, None):
            same("media_waiting_filter", uid, saving)
        queued, ids, files = same("media_orphan_batch", rows, set(saving), lambda: 3)
        assert [x[0] for x in queued] == [x[0] for x in ids] == [x[0] for x in files]
        assert not {x[0] for x in queued}.intersection(saving)


def test_archives_keep_per_user_order_and_every_reference():
    rows = [{"id": "a", "download_name": "A.jpg", "created": 8, "rel_path": "one/file"},
            {"id": "b", "download_name": "a.jpg", "created": 9, "rel_path": "one/file"}]
    _, assets = same("media_archive_entries", rows, PurePosixPath("root"))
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

    assert run(core) == run(reference)


def test_library_publication_selection_and_rollback():
    entries = {"a": {"size": 0}, "b": {"size": None}, "c": {"size": 3}}
    assert same("library_unpublished", entries, {"a"}) == ["c"]
    for folder in (True, False):
        item = "b" if folder else "a"
        assert same("library_item", entries, item, folder) is entries[item]
        for api in (core, reference):
            with pytest.raises(KeyError) as error:
                api.library_item(entries, item, not folder)
            assert error.value.args == (item,)
    for existing in ([], ["a"], ["b", "unknown"]):
        same("library_committed", existing, entries)
    for destination in ("  a/b ", ".hidden", "a\\b"):
        for legacy in (True, False):
            same("library_destination", {"owner": 1, "kind": "edit", "destination": destination}, legacy)
    same("library_transfers", {0: ("tmp0", 2), 1: ("tmp1", 3)}, PurePosixPath("library"), ["a", "b"], [1, 0])
