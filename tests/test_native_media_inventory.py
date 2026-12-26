"""Публикация результатов и обслуживание медиатеки."""
from copy import deepcopy
from pathlib import PurePosixPath

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected and original == args
    return result


def test_inventory_counts_references_and_retry_queue():
    rows = [dict(kind="audio", files=2, bytes=20), dict(kind="text", files=1, bytes=10)]
    assert same("media_usage", rows, ("image", "text", "audio"))["total"] == {"files": 3, "bytes": 30}
    columns = [("a", "source_media_id"), ("a", "media_id"), ("b", "media_id"), ("c", "media_id")]
    unknown = same("media_unknown", columns, {"a": ("media_id",)}, {("b", "media_id")})
    assert unknown == ["a.source_media_id", "c.media_id"]
    queue = [dict(media_id=s, rel_path=s + ".mp3") for s in ("ok", "busy", "gone")]
    selected = same("media_pending", queue, {"busy"})
    assert same("media_purged", selected, [selected[0]]) == ([("gone",)], [("ok",)])
    matches = [{"id": name} for name in ("b", "a", "c")]
    assert same("media_archive_rows", matches, ["c", "missing", "a"]) == [matches[2], matches[1]]


def test_stream_ranges_and_content_disposition():
    for spec in (None, "bytes=0-9", "bytes=-0", "bytes=3-", "bytes=-3", "bytes=22-", "bytes=0-1,4-5"):
        for size in (0, 7):
            same("media_range", spec, size)
    for name in (None, "", "файл.mp3"):
        same("media_headers", {"download_name": "a.ogg"}, name, False, "private")


def test_library_recovery_and_download_manifest_preserve_positions():
    a, b = "a" * 32, "b" * 32
    entries = {a: dict(size=0, path="root/one"), "other": dict(size=None, path="root")}
    assert same("library_unclaimed", entries, [a, b, b.upper(), 5, "invalid", ""]) == [b]
    assert same("library_previous", entries) == {a}
    assert core.library_legacy(entries, "root/")[0][1] is entries[a]
    same("library_legacy", entries, "")
    names = ["one", "two", "three"]
    prepared = {0: (100, 7), 2: (5, 1)}
    records = same("library_plan", names, prepared, "root", ["inherited"], {"one": a})
    assert records == [(PurePosixPath("root/one"), 100, 7, a), None, (PurePosixPath("root/three"), 5, 1, None)]
    assert same("library_downloaded", names, [a, None, b], {"three": (3, "record")}) == [[3, "record", b]]


def test_worker_result_name_is_portable():
    for name in ("x", "папка/файл", "ф\udc80"):
        same("media_result_name", name)
    for name in (None, 42, "a\\b", "C:file", "a/../b", "/a", "x//file", "./a", "file\x00part"):
        for module in (core, reference):
            with pytest.raises(ValueError, match="invalid result name"):
                module.media_result_name(name)
