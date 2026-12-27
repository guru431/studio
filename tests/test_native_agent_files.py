"""Текст редактора, визуализации, загрузка частями и возможности пульта Android."""
import json

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(name, *args):
    try:
        expected = getattr(reference, name)(*args)
    except (ValueError, OverflowError) as exc:
        with pytest.raises(type(exc)) as error:
            getattr(core, name)(*args)
        assert error.value.args == exc.args
    else:
        assert getattr(core, name)(*args) == expected
        return expected


def test_project_upload_and_move():
    for path in ("a/b", "%2e%2e/x", "a%5Cb", "x/%00", "%E2%90%80", "%ff", "%2Bx%2Fy", "%Qx", "я%20%20"):
        _same("project_upload_name", path, 12)
    for op, source, dest in [("move", "x", "y"), ("move", "x", ""), ("move", "x", "../y"),
                             ("move", "x", None), ("delete", "", None), ("create_file", "x", None)]:
        _same("project_file_operation", op, source, dest, 1024)
    for replace in (None, "1", ""):
        for header in ("bytes 0-3/7", "bytes 0-3/4", "bytes 0-3/3", "bad"):
            _same("project_upload_part", "a"*32, header, 4, replace)


def test_edit_and_preview_unicode_byte_limits():
    data = {"path": "notes", "version": "v", "text": "абв", "unexpected": True}
    for patch in ({}, {"text": "абвг"}, {"text": "\ud800"}, {"path": "../bad"}, {"version": 4}):
        body = data | patch
        _same("project_edit", json.dumps(body).encode(), 16, 6)
        for skill in (True, False):
            _same("project_preview_text", body, 6, skill)
    for invalid in (b"[]", b"broken", b"\xff"):
        _same("project_edit", invalid, 16, 6)
    for text in (b"\xef\xbb\xbftext", b"\x1c \t", b" \xff", "🚲".encode()):
        _same("project_pdf_text", text)


def test_visualizations_and_image_limits():
    for name in ("/a", "\\a", "C:test.html", "ж:folder", "folder/Fig.JPG"):
        _same("visualization_source", name, (".jpg", ".gif"))
    rows = [None, {"pid": "y", "dir": "a"}, {"pid": "x", "dir": 0}, {"pid": "x", "dir": "b"}]
    assert _same("visualization_directory", {"items": rows}, "x") == "b"
    for payload in ({}, {"image": "x"}, {"image": {"data": "A"*4}}, {"image": {"data": "A"*5}}):
        _same("project_image_payload", payload, True, 3)
    for kind in ("JPEG", "GIF", "PNG", "WEBP", "BMP", None):
        for height in (4000, 4001):
            _same("project_image_mime", kind, 4000, height)


def test_phone_waiting_input_and_monitor():
    response = {"control": "a"*32, "monitor": 0, "monitors": [{"id": 0, "width": 1, "height": 1, "primary": True}]}
    for android in (False, True):
        for data in ({"waiting": True}, response, response | {"touch": True}, response | {"touch": 1}):
            _same("desktop_open", data, android)
        for op, args in (("clipboard", {}), ("frame", {"monitor": 0}), ("frame", {"monitor": 1}), ("start", {})):
            _same("desktop_operation", op, args, android)
