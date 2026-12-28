"""Сравнение разборщиков без сетевых обращений."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_search_response_codes_and_redirects():
    for code in (200, 401, 403, 429):
        for raw in (b"<html>", b'{"tag":"ROBOTS_FILTER_FAILED"}', b'[]', b'{}'):
            _same("exa_response", raw, code, "invalid")
    for status in (200, 302):
        _same("web_redirect", "https://example.test/a/", status, {"location": "../b#f"}, {302})
    _same("web_content", b"<title>x</title><article>Hello<script>gone</script>!</article>", "text/html", None, ("script",))
    _same("web_content", b"\xe0\xe1", "text/plain", "cp1251", ())
    _same("web_failure", "search", "query", "текст", None)
    _same("web_failure", "youtube", "url", "example", "отказ")
    _same("youtube_metadata", b'{"entries":[]}', True, ValueError)
    for api in (core, reference):
        with pytest.raises(ValueError, match="субтитры"):
            api.youtube_metadata(b"null", False, ValueError)
        with pytest.raises(ValueError, match="пяти"):
            api.web_limits({"read_top": 2}, True, ["search"], 99, ValueError)
        assert api.web_limits({"read_top": 2}, True, ["search", "page"], 99, ValueError) == 2


def test_page_cache_copies_and_limits():
    for api in (core, reference):
        cache = {}
        value = {"text": "original"}
        api.web_cached_page("a", cache, value, 1)
        value["text"] = "changed"
        result = api.web_cached_page("a", cache, None, 1)
        assert result["text"] == "original"
        result.clear()
        api.web_cached_page("b", cache, value, 1)
        assert cache == {"a": {"text": "original"}}


def test_catalogue_links_and_selection():
    q = SimpleNamespace(query="Title!", trackers="allowed,unknown")
    for torrent in (True, False):
        _same("catalogue_targets", q, torrent, ("archive",), "allowed")
    _same("catalogue_payload", "zlib", b'{"books": [], "user": {"downloads_limit": 6}}')
    _same("catalogue_payload", "archive", b'{"response": {"docs":[1]}}')
    for source in ("archive", "flibusta", "libgen", "zlib"):
        _same("catalogue_download_request", source, "/book/3/abc", "value")
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.catalogue_download_request("zlib", "/book/3/abc", "")
    route = lambda source, href: (source, href)
    assert _same("catalogue_download_link", "archive", "abc", "pdf",
                 b'{"files":[{"name":"a b.pdf"}]}', route) == "/download/abc/a%20b.pdf"
    assert _same("catalogue_download_link", "zlib", "k", "pdf",
                 b'{"success":1, "file":{"downloadLink":"/file"}}', route) == ("zlib", "/file")
