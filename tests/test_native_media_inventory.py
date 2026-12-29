"""Публикация результатов и обслуживание медиатеки."""
from pathlib import PurePosixPath

import pytest

from studio_native import core


def test_inventory_counts_references_and_retry_queue(golden):
    rows = [dict(kind="audio", files=2, bytes=20), dict(kind="text", files=1, bytes=10)]
    assert golden(core.media_usage, rows, ("image", "text", "audio"), track=True)["total"] == {"files": 3, "bytes": 30}
    columns = [("a", "source_media_id"), ("a", "media_id"), ("b", "media_id"), ("c", "media_id")]
    unknown = golden(core.media_unknown, columns, {"a": ("media_id",)}, {("b", "media_id")}, track=True)
    assert unknown == ["a.source_media_id", "c.media_id"]
    queue = [dict(media_id=s, rel_path=s + ".mp3") for s in ("ok", "busy", "gone")]
    selected = golden(core.media_pending, queue, {"busy"}, track=True)
    assert golden(core.media_purged, selected, [selected[0]], track=True) == ([("gone",)], [("ok",)])
    matches = [{"id": name} for name in ("b", "a", "c")]
    assert golden(core.media_archive_rows, matches, ["c", "missing", "a"], track=True) == [matches[2], matches[1]]


def test_stream_ranges_and_content_disposition(golden):
    for spec in (None, "bytes=0-9", "bytes=-0", "bytes=3-", "bytes=-3", "bytes=22-", "bytes=0-1,4-5"):
        for size in (0, 7):
            golden(core.media_range, spec, size, track=True)
    for name in (None, "", "файл.mp3"):
        golden(core.media_headers, {"download_name": "a.ogg"}, name, False, "private", track=True)


def test_library_recovery_and_download_manifest_preserve_positions(golden):
    a, b = "a" * 32, "b" * 32
    entries = {a: dict(size=0, path="root/one"), "other": dict(size=None, path="root")}
    assert golden(core.library_unclaimed, entries, [a, b, b.upper(), 5, "invalid", ""], track=True) == [b]
    assert golden(core.library_previous, entries, track=True) == {a}
    assert core.library_legacy(entries, "root/")[0][1] is entries[a]
    golden(core.library_legacy, entries, "", track=True)
    names = ["one", "two", "three"]
    prepared = {0: (100, 7), 2: (5, 1)}
    records = golden(core.library_plan, names, prepared, "root", ["inherited"], {"one": a}, track=True)
    assert records == [(PurePosixPath("root/one"), 100, 7, a), None, (PurePosixPath("root/three"), 5, 1, None)]
    assert golden(core.library_downloaded, names, [a, None, b], {"three": (3, "record")}, track=True) == [[3, "record", b]]


def test_worker_result_name_is_portable(golden):
    for name in ("x", "папка/файл", "ф\udc80"):
        golden(core.media_result_name, name, track=True)
    for name in (None, 42, "a\\b", "C:file", "a/../b", "/a", "x//file", "./a", "file\x00part"):
        with pytest.raises(ValueError, match="invalid result name"):
            core.media_result_name(name)
