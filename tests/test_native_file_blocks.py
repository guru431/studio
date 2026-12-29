"""Потоковые контрольные суммы и предки выбранного файла."""
import hashlib
import zlib

import pytest

from studio_native import core


def test_file_hashes_and_incremental_bounds():
    raw = bytes(range(256)) * 1025
    for data in (b"", raw[:63], raw[:64], raw[:65], raw):
        blocks = [data[i:i+65536] for i in range(0, len(data), 65536)]
        expected = hashlib.sha256(data).hexdigest()
        assert core.file_sha256(iter(blocks)) == expected
        for full in (False, True):
            assert core.zip_sums(iter(blocks), full) == (zlib.crc32(data), len(data), expected if full else None)
        for size in (None, len(data)):
            link = core.LinkDigest(size)
            for block in blocks:
                link.update(block)
            assert link.finish() == (expected, len(data))
        with pytest.raises(ValueError, match="size"):
            link.update(b"x")
        assert link.finish() == (expected, len(data))
        with pytest.raises(ValueError, match="size"):
            core.LinkDigest(len(data)+1).finish()


def test_link_walk_must_reach_the_shared_root():
    tree = {"root": {"name": "secret", "id": "root", "media_id": None},
            "child": {"name": "folder", "id": "child", "parent_id": "root", "media_id": None}}
    leaf = {"name": "text", "id": "file", "parent_id": "child", "media_id": "m"}
    assert core.project_parent_path(leaf, "root", tree.__getitem__, 2) == "folder/text"
    assert core.project_parent_path(leaf, "file", tree.__getitem__, 1) == "text"
    with pytest.raises(ValueError):
        core.project_parent_path(leaf, "root", tree.__getitem__, 1)
    with pytest.raises(ValueError):
        core.project_parent_path(leaf, "root", lambda key: tree[key] | {"media_id": "m"}, 2)
    with pytest.raises(ValueError):
        core.project_parent_path(leaf, "root", lambda key: tree[key] | {"parent_id": "child"}, 2)


def test_desktop_contract_and_android_frame_fields(golden):

    for values in ([640, 2560], [640, 640], [False], None, [], ["1280"]):
        golden(core.desktop_status, {"active": False, "enabled": True, "resolutions": values})
    monitor = dict(id=0, width=800, height=600, primary=True)
    for selected in (0, 1, False, None):
        golden(core.desktop_start, {"control": "a"*32, "monitor": selected, "monitors": [monitor]})
    frame = {"image": "/9j/dGVzdP/Z", "frame_id": "c"*32, "orientation": 90,
             "monitor": 0, "width": 800, "height": 600, "screen_width": 1920, "screen_height": 1080}
    for android in (True, False):
        for diff in ({}, {"image": "bad="}, {"image": "----"}, {"orientation": 45}, {"width": 1601},
                     {"frame_id": "x"}, {"height": True}, {"screen_width": 65536}, {"monitor": 1}):
            golden(core.desktop_frame, frame | diff, 1024, 1600, 0, android)
        for event in ("tap", "text", "move", "swipe", "key", "home"):
            fields = {"events": [{"type": event}]}
            golden(core.desktop_input, fields, android)
            golden(core.desktop_input, fields | {"frame_id": "a"*32, "orientation": 0}, android)
    for text in ("", "я", "ab\0", "🙂"*4):
        golden(core.desktop_clipboard, {"text": text}, 3)
