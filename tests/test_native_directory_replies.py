"""Формы ответа и неизменяемые адреса справочников."""
from datetime import date
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_local_directory_and_currency():
    codes = SimpleNamespace(HTTP_STATUS={403: "no"}, ERROR_CODES={})
    _same("mts_local", "codes", "403", codes)
    _same("mts_local", "http", "", codes)
    assert _same("mts_local", "account", "", codes) is None
    root = ElementTree.fromstring('<ValCurs Date="01.01.2026"><Valute ID="a"><CharCode>USD</CharCode>'
                                  '<Nominal>1</Nominal><Value>1,2</Value></Valute></ValCurs>')
    for end in (None, date(2026, 1, 15)):
        q = SimpleNamespace(query="USD", start=date(2026, 1, 1), end=end)
        _same("reference_rates", root, q)
    _same("gutenberg_file", b"PK", "epub")
    _same("gutenberg_file", b"PK", "fb2")
    _same("gutenberg_file", b"invalid", "pdf")


def test_dates_and_fallback_errors():
    def error(message, status=422):
        raise LookupError(message, status)

    _same("reference_day_codes", b"0"*28, {"year": 2026, "month": 2}, error)
    for api in (core, reference):
        q = SimpleNamespace(when="февраль 2026", start=None, end=None)
        api.reference_timespan("calendar", q, lambda: date(2025, 1, 1))
        assert (q.start, q.end) == (date(2026, 2, 1), date(2026, 2, 28))
        with pytest.raises(ValueError):
            api.reference_timespan("calendar", q, None)
        with pytest.raises(LookupError) as failed:
            api.reference_calendar(2026, [{"year": 2026, "months": []}], error)
        assert failed.value.args[1] == 422
        with pytest.raises(LookupError) as failed:
            api.reference_day_codes(b"?", {"year": 2026, "month": 2}, error)
        assert failed.value.args[1] == 502


def test_route_and_header_policy():
    url = "https://example.test/books/"
    response = SimpleNamespace(is_redirect=True, headers={"location": "f"})
    _same("catalogue_redirect", url, response, True, 2)
    assert _same("catalogue_redirect", url, response, False, 2) is None
    assert _same("catalogue_redirect", url, response, True, 0) is None
    for download in (True, False):
        method, options = _same("catalogue_channel", "zlib", "/eapi/books", "scoped", download, None, {"a": 1}, {})
        assert method == "POST"
        assert ("Cookie" in options["headers"]) is not download
    for api in (core, reference):
        opts = {}
        assert api.reference_route("mts", {"STUDIO_ROUTE_MTS": "fallback"}, opts, False) == (True, True)
        assert opts["follow_redirects"] is False
        with pytest.raises(ValueError):
            api.reference_proxy(url, lambda _: True)
        with pytest.raises(ValueError):
            api.reference_proxy("https://example.test", lambda _: False)
