"""Контракт выдачи «Моих файлов» и подготовки запросов к серверу MCP."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")

MEDIA = {".png": "image/png"}
TEXT = {".md", ".srt", ".vtt"}


def test_listing_skips_invalid_names_and_lookup_checks_the_whole_folder():
    reply = {"entries": [None, {"name": "../x"}, {"name": "a.PNG", "dir": True},
                         {"name": "a.PNG", "size": 42}, {"name": "text.md"}, {"name": "b"}],
             "zip_exclude": True, "total_bytes": 100}
    args = (reply, "📂", 10, 3, MEDIA, TEXT)
    listing = core.personal_listing(*args)
    assert listing == reference.personal_listing(*args)
    assert [row.get("preview_kind") for row in listing["entries"]] == [None, "image/png", "text"]
    for name in ("../x", "a.PNG", "b", "missing"):
        assert core.personal_entry(reply, name, 10) == reference.personal_entry(reply, name, 10)
    assert core.personal_entry(reply, "a.PNG", 10)["size"] == 42
    assert all("preview_kind" not in row for row in reply["entries"] if row)


def test_server_caps_section_order_and_optional_metadata():
    rows = [(1, "MCP", 1, {"chunk": 500, "max_upload": 1000}),
            (2, "Каталог", 0, {"chunk": 20, "max_upload": 200})]
    for local, found in [(False, None), (True, None), (True, set()), (True, {"ocr", "photo", "chat"})]:
        args = (rows, 100, local, ("photo", "video", "ocr"), found)
        assert core.personal_servers(*args) == reference.personal_servers(*args)
    assert [item["chunk"] for item in core.personal_servers(rows, 100, False, (), None)] == [100, 20]
    for name in (None, "📝"):
        args = ("id", 1, "MCP", name, 0, 1.5, 2.5)
        assert core.personal_link_card(*args) == reference.personal_link_card(*args)


def test_trash_limits_raw_input_and_upload_uses_strict_boolean():
    item = {"id": "a" * 32, "path": "x", "deleted": 5, "size": True}
    reply = [None, dict(item, path=2), dict(item, id="B" * 32), item, dict(item, size=1)]
    assert core.personal_trash(reply, 4) == reference.personal_trash(reply, 4) == [dict(item, size=0)]
    for value in (None, [], {"done": 1, "size": -1}, {"done": True, "size": 10**30}):
        assert core.personal_upload(value) == reference.personal_upload(value)


def test_zip_validates_exclusions_and_names_the_archive():
    for engine in (reference, core):
        assert engine.personal_zip("", [], 4) == ({"path": ""}, "files.zip")
        assert engine.personal_zip("a/б", ["в"], 4) == ({"path": "a/б", "exclude": ["в"]}, "б.zip")
        for invalid in ("", ".", "..", "a/b", "12345"):
            with pytest.raises(ValueError, match="^name$"):
                engine.personal_zip("", [invalid], 4)


def test_content_range_preserves_unicode_digits_and_error_categories():
    for engine in (reference, core):
        assert engine.personal_range("bytes */0", 2) == (0, 0)
        assert engine.personal_range("bytes ٠-١/٣", 2) == (2, 3)
        assert engine.personal_range("bytes 12-13/20", 2) == (2, 20)
        for header, code in [("0-1/2", "format"), ("bytes +0-1/2", "format"), ("bytes 0-0/1234567890123456", "format"),
                             ("bytes 1-0/2", "range"), ("bytes 0-2/2", "range"), ("bytes 0-2/3", "limit")]:
            with pytest.raises(ValueError, match=f"^{code}$"):
                engine.personal_range(header, 2)


def test_preview_preserves_web_content_and_limits_text_by_character():
    text = "д" * 59_999 + "📄…"
    for kind in ("text", "html", "svg"):
        assert core.personal_preview_text(kind, text) == reference.personal_preview_text(kind, text)
    assert core.personal_preview_text("text", text).endswith("📄")
    for name in ("a.md", "A.VTT", "B.srt", "без расширения"):
        for force_text in (True, False):
            args = (name, force_text, MEDIA, TEXT)
            assert core.personal_preview_name(*args) == reference.personal_preview_name(*args)
