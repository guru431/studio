"""Выгрузка разделов, общие проекты и двоичные поля адресов."""
import pytest

from studio_native import core


def test_export_substitutes_parent_and_uses_checked_file_lookup():
    class Files(dict):
        def get(self, key):
            seen.append(key)
            return super().get(key)

    project = dict(id="p", name="private", description="private", context="private",
                   user_id=1, inbox=0, memory_on=1)
    entries = [dict(id="f", parent_id=None, name="private", user_id=1, media_id=None),
               dict(id="x", parent_id="f", name="X", user_id=2, media_id="m", source_section="chat")]
    seen = []
    card = core.takeout_project(2, project, iter(entries), Files(m="file"), True, ["private"])
    assert "private" not in repr(card)
    assert not card["memory_on"] and not card["memory"]
    assert seen == ["m"] and card["files"][0]["name"] == "folder-f"
    assert core.takeout_tree(iter([card])) == {"projects": 1, "folders": 1, "files": 1}
    seen.clear()
    page = [dict(media_id="missing", server_id=3), dict(media_id="m", source_media_id="s", server_id=5)]
    items, sources = core.takeout_gallery(page, Files(m="file"), dict, ("media_id", "source_media_id"))
    assert sources == {5} and seen == ["missing", "m", "s"]
    assert items[0]["file"] == "file" and items[0]["source_media_id"] is items[0]["source_file"] is None
    assert page[1]["source_media_id"] == "s"


def test_export_order_tokens_and_manifest(golden):
    sections = core.export_options(["code", "photo", "code"], ("photo", "chat", "code"))
    assert sections == ("photo", "code")
    with pytest.raises(ValueError):
        core.export_options(["invalid"], sections)
    exports = {str(i): (uid, sections, i) for i, uid in enumerate((2, 1, 2, 1, 1, 1))}
    core.export_limits(exports, None, 11, 10, 2)
    assert list(exports) == ["1", "2", "3", "4", "5"]
    core.export_limits(exports, 1, 11, 10, 2)
    assert list(exports) == ["2", "4", "5"]
    row = dict(id="m", mime="text/plain", download_name="test.txt", created=3)
    media = core.takeout_media_entry(row, "m.txt", 1024, "0"*64)
    manifest = golden.check("manifest", core.takeout_manifest(7, 42, {"login": "test"}, sections, {}, [media], [], iter(["z", "a"])))
    assert manifest["missing"] == ["a", "z"]


def test_push_host_and_urlsafe_fields(golden):
    hosts = ("example.test", ".push.test")
    for value in ("https://EXAMPLE.test/a", "https://a.push.test", "https://push.test", "http://example.test",
                  "https://example.test:443", "https://bad@a.push.test", "https://[", "https://example.test\n", None):
        golden.check("push_target", core.push_target(value, 200, hosts))
    for size in range(12):
        data = (b"\xfb\xff\xfe" * 4)[:size]
        value = core.url64(data)
        golden.check("url64", value)
        for text in (value, value + "===", value.replace("-", "+")):
            assert core.unurl64(text) == data
    for invalid in ("!", "x", "é"):
        with pytest.raises(ValueError):
            core.unurl64(invalid)
