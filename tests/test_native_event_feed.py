"""Паритет выдачи событий и HTML-предпросмотра с эталонной реализацией."""
from copy import deepcopy

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def test_repeated_receipt_and_private_overlay():
    for data in ({}, {"turn": 1}, {"repeat": "other", "turn": "ход\ud800", "more": True}):
        for op in ("turn", "steer"):
            same("receipt_response", op, data)
    data = {"overlay": "secret", "settings": {"overlay": "secret", "keep": 1}, "text": "😀\ud800"}
    projected = same("without_overlay", data)
    assert projected["settings"] is not data["settings"]
    for k in ("settings", "snapshot", "other"):
        event = {"k": k, **data}
        assert "secret" in same("bridge_event_line", event, 1, False)
        assert ("secret" in same("bridge_event_line", event, 1, True)) == (k == "other")
    assert same("bridge_sse", "snapshot", data).isascii()


def test_done_unsent_belongs_to_viewer_and_invalid_events_preserve_termination():
    event = {"k": "done", "unsent": [{"actor": 1, "id": "a" * 16, "text": "first"},
                                     {"actor": 2, "id": "b" * 16, "text": "second"}]}
    line = same("bridge_event_line", event, 1, True)
    assert "first" in line and "second" not in line
    for invalid in (float("nan"), float("inf")):
        assert same("bridge_event_line", {"k": "snapshot", "value": invalid}, None, False) is None
        assert same("bridge_event_line", {"k": "done", "value": invalid}, None, False) == "event: done\ndata: {}\n\n"


def test_preview_directory_uses_bridge_path_flavor():
    for source, root in ((r"C:\Project\art\x.html", "c:/project"), ("//host/share/view.html", "//host/share"),
                         ("/dir/file", "/dir"), ("/directory/file", "/dir"), ("work/../file", ""),
                         ("work//file", ""), ("view.html", ""), ("C:/file", "relative"), ("a/b/c", "")):
        same("preview_directory", source, root)


def test_preview_unicode_offsets_script_escaping_and_external_switch():
    text = "😀\r\n图<img\n x>я<a>ф"
    assert same("preview_fragment", text, [(2, 1, 8, "one"), (3, 4, 3, "two")]) == "😀\r\n图oneяtwoф"
    for fragment in ("", "LuCIDE", "lucİde", "lucıde"):
        for images in ([], [(["</script>😀"], "data:image/png;base64,A")]):
            html = same("preview_document", "<body>", fragment, images, "icons.js", "images.js")
            assert ("icons.js" in html) == bool(fragment)
            assert ("\\u003c/script>" in html) == bool(images)
    for external in (True, False):
        policy = same("preview_policy", external, "cdn", "fonts")
        assert ("cdn" in policy) == external
