"""Формы ответа и неизменяемые адреса справочников."""
from datetime import date
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from studio_native import core


def test_local_directory_and_currency(golden):
    codes = SimpleNamespace(HTTP_STATUS={403: "no"}, ERROR_CODES={})
    golden(core.mts_local, "codes", "403", codes)
    golden(core.mts_local, "http", "", codes)
    assert core.mts_local("account", "", codes) is None
    root = ElementTree.fromstring('<ValCurs Date="01.01.2026"><Valute ID="a"><CharCode>USD</CharCode>'
                                  '<Nominal>1</Nominal><Value>1,2</Value></Valute></ValCurs>')
    for end in (None, date(2026, 1, 15)):
        q = SimpleNamespace(query="USD", start=date(2026, 1, 1), end=end)
        golden(core.reference_rates, root, q)
    assert core.gutenberg_file(b"PK", "epub") == ('book.epub', None)
    assert core.gutenberg_file(b"PK", "fb2") == ('book.fb2', '.fb2')
    assert core.gutenberg_file(b"invalid", "pdf") is None


def test_dates_and_fallback_errors():
    def error(message, status=422):
        raise LookupError(message, status)

    assert core.reference_day_codes(b"0"*28, {"year": 2026, "month": 2}, error) == {}
    q = SimpleNamespace(when="февраль 2026", start=None, end=None)
    core.reference_timespan("calendar", q, lambda: date(2025, 1, 1))
    assert (q.start, q.end) == (date(2026, 2, 1), date(2026, 2, 28))
    with pytest.raises(ValueError):
        core.reference_timespan("calendar", q, None)
    with pytest.raises(LookupError) as failed:
        core.reference_calendar(2026, [{"year": 2026, "months": []}], error)
    assert failed.value.args[1] == 422
    with pytest.raises(LookupError) as failed:
        core.reference_day_codes(b"?", {"year": 2026, "month": 2}, error)
    assert failed.value.args[1] == 502


def test_route_and_header_policy(golden):
    url = "https://example.test/books/"
    response = SimpleNamespace(is_redirect=True, headers={"location": "f"})
    assert core.catalogue_redirect(url, response, True, 2) == 'https://example.test/books/f'
    assert core.catalogue_redirect(url, response, False, 2) is None
    assert core.catalogue_redirect(url, response, True, 0) is None
    for download in (True, False):
        method, options = golden(core.catalogue_channel, "zlib", "/eapi/books", "scoped", download, None, {"a": 1}, {})
        assert method == "POST"
        assert ("Cookie" in options["headers"]) is not download
    opts = {}
    assert core.reference_route("mts", {"STUDIO_ROUTE_MTS": "fallback"}, opts, False) == (True, True)
    assert opts["follow_redirects"] is False
    with pytest.raises(ValueError):
        core.reference_proxy(url, lambda _: True)
    with pytest.raises(ValueError):
        core.reference_proxy("https://example.test", lambda _: False)
