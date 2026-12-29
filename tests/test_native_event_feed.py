"""Проверка выдачи событий и HTML-предпросмотра."""


from studio_native import core


def test_repeated_receipt_and_private_overlay(golden):
    for data in ({}, {"turn": 1}, {"repeat": "other", "turn": "ход\ud800", "more": True}):
        for op in ("turn", "steer"):
            golden(core.receipt_response, op, data, track=True)
    data = {"overlay": "secret", "settings": {"overlay": "secret", "keep": 1}, "text": "😀\ud800"}
    projected = golden(core.without_overlay, data, track=True)
    assert projected["settings"] is not data["settings"]
    for k in ("settings", "snapshot", "other"):
        event = {"k": k, **data}
        assert "secret" in golden(core.bridge_event_line, event, 1, False, track=True)
        assert ("secret" in golden(core.bridge_event_line, event, 1, True, track=True)) == (k == "other")
    assert golden(core.bridge_sse, "snapshot", data, track=True).isascii()


def test_done_unsent_belongs_to_viewer_and_invalid_events_preserve_termination(golden):
    event = {"k": "done", "unsent": [{"actor": 1, "id": "a" * 16, "text": "first"},
                                     {"actor": 2, "id": "b" * 16, "text": "second"}]}
    line = golden(core.bridge_event_line, event, 1, True, track=True)
    assert "first" in line and "second" not in line
    for invalid in (float("nan"), float("inf")):
        assert golden(core.bridge_event_line, {"k": "snapshot", "value": invalid}, None, False, track=True) is None
        assert golden(core.bridge_event_line, {"k": "done", "value": invalid}, None, False, track=True) == "event: done\ndata: {}\n\n"


def test_preview_directory_uses_bridge_path_flavor(golden):
    for source, root in ((r"C:\Project\art\x.html", "c:/project"), ("//host/share/view.html", "//host/share"),
                         ("/dir/file", "/dir"), ("/directory/file", "/dir"), ("work/../file", ""),
                         ("work//file", ""), ("view.html", ""), ("C:/file", "relative"), ("a/b/c", "")):
        golden(core.preview_directory, source, root, track=True)


def test_preview_unicode_offsets_script_escaping_and_external_switch(golden):
    text = "😀\r\n图<img\n x>я<a>ф"
    assert golden(core.preview_fragment, text, [(2, 1, 8, "one"), (3, 4, 3, "two")], track=True) == "😀\r\n图oneяtwoф"
    for fragment in ("", "LuCIDE", "lucİde", "lucıde"):
        for images in ([], [(["</script>😀"], "data:image/png;base64,A")]):
            html = golden(core.preview_document, "<body>", fragment, images, "icons.js", "images.js", track=True)
            assert ("icons.js" in html) == bool(fragment)
            assert ("\\u003c/script>" in html) == bool(images)
    for external in (True, False):
        policy = golden(core.preview_policy, external, "cdn", "fonts", track=True)
        assert ("cdn" in policy) == external
