"""Сравнение разборщиков без сетевых обращений."""
from types import SimpleNamespace

import pytest

from studio_native import core


def test_search_response_codes_and_redirects(golden):
    for code in (200, 401, 403, 429):
        for raw in (b"<html>", b'{"tag":"ROBOTS_FILTER_FAILED"}', b'[]', b'{}'):
            golden(core.exa_response, raw, code, "invalid")
    for status in (200, 302):
        golden(core.web_redirect, "https://example.test/a/", status, {"location": "../b#f"}, {302})
    golden(core.web_content, b"<title>x</title><article>Hello<script>gone</script>!</article>", "text/html", None, ("script",))
    assert core.web_content(b"\xe0\xe1", "text/plain", "cp1251", ()) == ('', 'аб')
    golden(core.web_failure, "search", "query", "текст", None)
    assert core.web_failure("youtube", "url", "example", "отказ") == {'kind': 'youtube', 'url': 'example', 'error': 'отказ'}
    assert core.youtube_metadata(b'{"entries":[]}', True, ValueError) == {'entries': []}
    with pytest.raises(ValueError, match="субтитры"):
        core.youtube_metadata(b"null", False, ValueError)
    with pytest.raises(ValueError, match="пяти"):
        core.web_limits({"read_top": 2}, True, ["search"], 99, ValueError)
    assert core.web_limits({"read_top": 2}, True, ["search", "page"], 99, ValueError) == 2


def test_page_cache_copies_and_limits():
    cache = {}
    value = {"text": "original"}
    core.web_cached_page("a", cache, value, 1)
    value["text"] = "changed"
    result = core.web_cached_page("a", cache, None, 1)
    assert result["text"] == "original"
    result.clear()
    core.web_cached_page("b", cache, value, 1)
    assert cache == {"a": {"text": "original"}}


def test_catalogue_links_and_selection(golden):
    q = SimpleNamespace(query="Title!", trackers="allowed,unknown")
    for torrent in (True, False):
        golden(core.catalogue_targets, q, torrent, ("archive",), "allowed")
    assert core.catalogue_payload("zlib", b'{"books": [], "user": {"downloads_limit": 6}}') == ([], {'downloads_limit': 6})
    assert core.catalogue_payload("archive", b'{"response": {"docs":[1]}}') == ([1], None)
    for source in ("archive", "flibusta", "libgen", "zlib"):
        golden(core.catalogue_download_request, source, "/book/3/abc", "value")
    with pytest.raises(ValueError):
        core.catalogue_download_request("zlib", "/book/3/abc", "")
    route = lambda source, href: (source, href)
    assert core.catalogue_download_link("archive", "abc", "pdf",
                 b'{"files":[{"name":"a b.pdf"}]}', route) == "/download/abc/a%20b.pdf"
    assert core.catalogue_download_link("zlib", "k", "pdf",
                 b'{"success":1, "file":{"downloadLink":"/file"}}', route) == ("zlib", "/file")
