"""Проверка каталогов по фиктивным запросам, без сетевого доступа."""
from collections import OrderedDict

from studio_native import core


def test_catalogue_route_and_account(golden):
    base = "https://books.example.test"
    for origin in (base + "//", "", base + "?q=2", base + "#file", "http://example.test", "https://abc@example.test"):
        golden(core.catalogue_origin, origin)
    for link in ("/book?x=1", "/folder/%2e%2e/book", "/%5cname", "../book", "//cdn.example.test/book",
                 "https://unrelated.example.test", "https://@books.example.test", "https://books.example.test/#bad"):
        golden(core.catalogue_file_route, base, link, "extra.example.test, CDN.example.test ")
    for raw in ("oops", "{}", "[]", '{"3":null}', '{"3":{"userid":"12","key":"_a-Bc123"}}',
                '{"3":{"userid":12,"key":"_a-Bc123"}}', '{"3":{"userid":"12","key":"short"}}'):
        golden(core.catalogue_account, raw, 3)
    for name in ("jackett", "archive", "zlib"):
        for route in ("/search", "/eapi/books"):
            for download in (True, False):
                golden(core.catalogue_headers, name, route, "value", download, "fixture")


def test_catalogue_result_is_private_scoped_and_expires(golden):
    rows = [{"source": "zlib", "url": "https://books.example.test/a", "_file": "/book/3/abc", "format": "pdf"}]
    searches = OrderedDict({(2, "tag"): (100, rows), (3, "tag"): (100, [{"private": False}])})
    for uid in (2, 3, 4):
        for kind in (None, True, False):
            for now in (99, 100):
                golden(core.catalogue_recall, searches, uid, "tag", now, kind)
    assert "_file" not in golden(core.catalogue_response, rows, "tag", [], 2)["results"][0]
    for patch in ({}, {"_file": "/book/../abc"}, {"format": "bad"}, {"url": "https://books.example.test.evil.test/"}):
        for number in (0, 1, 2):
            golden(core.catalogue_selection, [rows[0] | patch], number, {"pdf"}, lambda name: "https://books.example.test")
    for entries in ([], [("A.PDF", b"pdf")], [("x.txt", b"txt")], [("a.pdf", b"1"), ("b.pdf", b"2")]):
        golden(core.catalogue_unpacked, entries, "pdf")
