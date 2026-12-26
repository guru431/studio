"""Выгрузка разделов, общие проекты и двоичные поля адресов."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_export_substitutes_parent_and_uses_checked_file_lookup():
    class Files(dict):
        def get(self, key):
            seen.append(key)
            return super().get(key)

    project = dict(id="p", name="private", description="private", context="private",
                   user_id=1, inbox=0, memory_on=1)
    entries = [dict(id="f", parent_id=None, name="private", user_id=1, media_id=None),
               dict(id="x", parent_id="f", name="X", user_id=2, media_id="m", source_section="chat")]
    for engine in (reference, core):
        seen = []
        card = engine.takeout_project(2, project, iter(entries), Files(m="file"), True, ["private"])
        assert "private" not in repr(card)
        assert not card["memory_on"] and not card["memory"]
        assert seen == ["m"] and card["files"][0]["name"] == "folder-f"
        assert engine.takeout_tree(iter([card])) == {"projects": 1, "folders": 1, "files": 1}
        seen.clear()
        page = [dict(media_id="missing", server_id=3), dict(media_id="m", source_media_id="s", server_id=5)]
        items, sources = engine.takeout_gallery(page, Files(m="file"), dict, ("media_id", "source_media_id"))
        assert sources == {5} and seen == ["missing", "m", "s"]
        assert items[0]["file"] == "file" and items[0]["source_media_id"] is items[0]["source_file"] is None
        assert page[1]["source_media_id"] == "s"


def test_export_order_tokens_and_manifest():
    outputs = []
    for engine in (reference, core):
        sections = engine.export_options(["code", "photo", "code"], ("photo", "chat", "code"))
        assert sections == ("photo", "code")
        with pytest.raises(ValueError):
            engine.export_options(["invalid"], sections)
        exports = {str(i): (uid, sections, i) for i, uid in enumerate((2, 1, 2, 1, 1, 1))}
        engine.export_limits(exports, None, 11, 10, 2)
        assert list(exports) == ["1", "2", "3", "4", "5"]
        engine.export_limits(exports, 1, 11, 10, 2)
        assert list(exports) == ["2", "4", "5"]
        row = dict(id="m", mime="text/plain", download_name="test.txt", created=3)
        media = engine.takeout_media_entry(row, "m.txt", 1024, "0"*64)
        outputs.append(engine.takeout_manifest(7, 42, {"login": "test"}, sections, {}, [media], [], iter(["z", "a"])))
    assert outputs[0] == outputs[1] and outputs[1]["missing"] == ["a", "z"]


def test_push_host_and_urlsafe_fields():
    hosts = ("example.test", ".push.test")
    for value in ("https://EXAMPLE.test/a", "https://a.push.test", "https://push.test", "http://example.test",
                  "https://example.test:443", "https://bad@a.push.test", "https://[", "https://example.test\n", None):
        assert core.push_target(value, 200, hosts) == reference.push_target(value, 200, hosts)
    for size in range(12):
        data = (b"\xfb\xff\xfe" * 4)[:size]
        value = core.url64(data)
        assert value == reference.url64(data)
        for text in (value, value + "===", value.replace("-", "+")):
            assert core.unurl64(text) == reference.unurl64(text) == data
    for invalid in ("!", "x", "é"):
        with pytest.raises(ValueError):
            core.unurl64(invalid)
