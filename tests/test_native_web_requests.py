"""Веб-инструменты, источник ссылки и определения поисковых запросов."""
from collections import OrderedDict
from types import SimpleNamespace
from xml.etree import ElementTree

import httpx
import pytest

from studio_native import core, reference


def same(fn, *args):
    result = getattr(core, fn)(*args)
    assert result == getattr(reference, fn)(*args)
    return result


def test_only_known_destinations_and_available_tools():
    names = {"read_page": "page", "web_search": "search"}
    specs = {"page": ("", "", "url"), "search": ("", "", "query")}
    known = {"https://example.test/a": "https://Example.test/a/"}
    for arguments in ('{"url":"https://example.test/a#part"}', '{"url":"https://other.test/"}',
                      '{"query":" одна "}', "[]", "{", "null"):
        same("web_arguments", arguments)
        for name in (*names, "not_a_tool"):
            for kinds in (None, [], ["search"]):
                same("web_call_plan", name, arguments, kinds, known, names, specs, set(), (20, 100), "absent", "outside")
        for kind in ("search", "page", "gone"):
            same("web_call_arguments", kind, arguments, specs, 10, 10)
            same("web_call_label", kind, {"url": "a", "query": "b"}, specs, 20)
    _, call = core.web_call_plan("read_page", '{"url":"https://example.test/a#part"}',
                                 None, known, names, specs, set(), (20, 100), "", "")
    assert call[-1] == "https://Example.test/a/"


def test_unknown_tool_names_are_rejected_before_decoding_arguments():
    name = "bad\ud800"
    refusal, plan = same("web_call_plan", name, "{", [], {}, {}, {}, set(), (10, 10), "unknown", "outside")
    assert refusal == {"kind": "unknown", "error": "unknown"} and plan is None
    assert same("web_call_arguments", name, "{}", {}, 10, 10) == {}
    assert same("web_call_label", name, {}, {}, 10) == ""


def test_public_page_protocol_and_headers():
    for url in ("http://example.test/x", "https://example.test:443", "http://192.0.2.1/"):
        same("web_page_target", url)
        same("web_page_headers", httpx.URL(url), "example.test" in url)
    with pytest.raises(ValueError, match="port"):
        core.web_page_target("https://example.test:8443/path")
    for key in ("", "test", "bad\n", "ключ"):
        same("web_exa_headers", key)


def test_catalogue_requests_and_cache():
    books = ("archive", "flibusta", "zlib", "libgen")
    assert same("catalogue_setting", "archive", books, {}) == "https://archive.org"
    for source in books:
        same("catalogue_search", source, "поиск", "epub")
    same("catalogue_items", "archive", {"response": {"docs": ["a"]}})
    same("catalogue_items", "flibusta", ElementTree.fromstring('<feed xmlns="urn:books"><entry/></feed>'))
    cache = OrderedDict({(1, "dead"): (2., [])})
    assert core.catalogue_store(cache, 3, [1], 3., "tag") == "tag"
    assert cache == {(3, "tag"): (86403., [1])}


def test_preapproved_metadata():
    directory = SimpleNamespace(st_uid=0, st_mode=0o40755)
    for uid in (0, 1000):
        for mode in (0o40755, 0o100755, 0o100777, 0o100744):
            records = [directory, SimpleNamespace(st_uid=uid, st_mode=mode)]
            for size in (1, 128 << 20, (128 << 20) + 1):
                same("approved_files", records, size)
