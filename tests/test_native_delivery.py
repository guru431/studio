from io import BytesIO
from zipfile import ZipFile
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_public_file_range_and_snapshot_lifetime():
    headers = {"Accept-Encoding": "gzip"}
    for value in ("", "bytes=-1", "bytes=3-9", "bytes=١-٢", "bytes=1-2,4-6", "bytes=1-2\n", "bytes=" + "4"*60 + "-"):
        same("file_request_headers", headers, {"X": "1"}, value)
    assert headers["Accept-Encoding"] == "gzip"
    held = {"old": (None, 5, None), "new": (None, 4, None)}
    for size, expires in [(1, 25), (4, 25), (12, 25), (2, 20)]:
        same("file_link_snapshot", held, True, expires, 20, size, 2, 10)
    same("file_link_write", ("id", "hash", 7, 1), "v", (b"path", b"name", b"value"), 5, 1, 30, 20)
    assert same("file_link_matches", {"size": None, "mtime": 8}, {"size": 1, "mtime": 8})
    assert not same("file_link_matches", {"size": 2, "mtime": 8}, {"size": 1, "mtime": 8})
    for api in (reference, core):
        ids, ips = set(), set()
        assert api.file_link_slot(ids, ips, "a", "1", 2)
        assert not api.file_link_slot(ids, ips, "a", "2", 2)
        assert not api.file_link_slot(ids, ips, "b", "1", 2)
        assert ids == {"a"} and ips == {"1"}


def test_folder_links_and_identical_creation_time():
    row = dict(id="l", audience="selected", recipients="[7]")
    assert same("file_link_open", "scope", row, 10, {"f": "x"}, "f", lambda: "session").endswith('"session"]')
    assert same("file_link_open", "scope", row, 10, {}, "f", None) is None
    for uid in (7, 8):
        for locked in (True, False):
            session = SimpleNamespace(id=uid), "csrf", False, locked
            assert same("folder_link_audience", row, session, bool) == (uid == 7 and not locked)
    same("folder_link_write", ("id", "hash", b"sealed", 7), SimpleNamespace(hours=2, item="f", audience="users", limit=1),
         [8, 9], None, 100)
    for token in ("key", None):
        for streaming in (True, False):
            same("folder_link_query", "SELECT 1", " AND available", 20, token, "x", streaming)
    local = dict(id="x", created=10, server_id=1, server="a", name_enc="file", size=1, expires=40)
    projects = [dict(id="y", created=10), dict(id="z", created=12)]
    assert [r["id"] for r in same("file_link_cards", [local], str, projects)] == ["z", "x", "y"]


def test_project_images_and_package_manifest():
    data = {"data": "YQ=="}
    same("preview_raster", "image/png", data)
    for path in ("a.htm", "a.HTML", "папка/test.Svg", "svg", "a.html.xml"):
        same("preview_web_kind", path)
    for api in (core, reference):
        images = api.PreviewImages(4, 3)
        assert images.limit == 3 and images.append(["a"], data, "image/png", 3)
        assert images.limit == 1
        with pytest.raises(ValueError):
            images.append(["b"], data, "image/png", 2)
        assert not images.append(["b"], data, "image/png", 1)
        assert images.items == [(["a"], "data:image/png;base64,YQ=="), (["b"], "data:image/png;base64,YQ==")]
    same("package_manifest", "{}", 7)
    for prefix in ("", "studio-agent/"):
        with ZipFile(BytesIO(), "w") as archive:
            archive.writestr(prefix + "studio_agent/__init__.py", 'VERSION = "1.2.3"\n')
            same("package_info", archive, "hash", 100)


def test_photo_form_resets_mask_before_history_retry():
    class Error(ValueError):
        pass

    def decode(raw, kind, extra_files, **options):
        if "file_fields" not in options:
            extra_files["mask"] = b"old"
            raise Error("missing")
        assert not extra_files
        if raw == b"bad":
            extra_files["mask"] = b"new"
            raise Error("no source")
        return {"prompt": "test"}, b"source"

    assert same("photo_form", b"ok", "mime", True, 50, decode, Error, "missing", "brush")[2] is None
    for api in (core, reference):
        with pytest.raises(Error) as error:
            api.photo_form(b"bad", "mime", True, 50, decode, Error, "missing", "brush")
        assert error.value.args == ("brush", 422)


def test_static_snapshot_uses_original_bytes_and_graph():
    entries = [("js/app.js", b"import './shared.js';\r\nimport './sub/../shared.js';"),
               ("js/shared.js", b"import './app.js';"), ("js/lock-start.js", b""),
               ("js/chat.js", b"import '/static/js/shared.js';\nimport './lazy.js';"),
               ("js/lazy.js", b""), ("a.png", b"\x00\x01")]
    version, assets = same("static_snapshot", entries, lambda _: ("image/png", None))
    assert version == core.static_version(entries)
    assert "\r" not in same("snapshot_text", assets, "js/app.js")
    assert same("snapshot_preloads", assets, ["chat"])["chat"] == ["js/chat.js", "js/lazy.js"]
    assets["js/chat.js"] = (b"import '../../private.js';", "", "")
    for api in (reference, core):
        with pytest.raises(ValueError, match="Invalid local module dependency"):
            api.snapshot_preloads(assets, ["chat"])
