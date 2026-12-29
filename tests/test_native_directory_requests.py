"""Справочники без сети и реквизитов."""
from datetime import date
from types import SimpleNamespace

import pytest

from studio_native import core


def test_service_methods_and_status_codes(golden):
    for host in ("xmlcalendar.ru", "isdayoff.ru", "www.cbr.ru", "archive.org", "gutendex.com", "www.gutenberg.org"):
        key, method, options = golden(core.reference_http, host, False, None, None, {"x": "y"})
        assert method == "GET" and "headers" not in options and key != "mts"
    with pytest.raises(KeyError):
        core.reference_http("other.example", False, None, None, None)
    service, method, options = golden(core.reference_http, "", True, {}, {}, {"x": "y"})
    assert service == "mts" and method == "POST" and options["headers"]["x"] == "y"
    for status in (200, 201, 299, 300, 404, 502):
        golden(core.reference_refusal, status, "не найдено")
    assert golden(core.reference_refusal, 404, None)[1] == 502


def test_period_boundaries_and_same_month_fallback(golden):
    start = date(2024, 1, 1)
    for end in (None, date(2023, 12, 31), date(2024, 12, 31), date(2025, 1, 1)):
        golden(core.reference_period, start, end)
    assert golden(core.calendar_requests, start, start)[1]["month"] == 1
    assert golden(core.calendar_requests, start, date(2024, 3, 1))[1] is None
    assert len(golden(core.calendar_requests, date(2023, 12, 31), start)[0]) == 2
    golden(core.rates_requests, date(2023, 12, 31), start, {"USD": "code1", "EUR": "code2"})


def test_actions_keep_torrent_gates_and_private_numbers(golden):
    def query():
        return SimpleNamespace(catalogues=False, search_id="", language="ru", fallback=False, playlist=True,
                               number="42", query="Тест", category="books", limit=20)

    for action in ("mts-personal", "rates", "calendar", "youtube", "video-info", "book", "books", "torrents",
                   "catalogue-book", "invalid"):
        for categories in ({"books"}, {"movies"}):
            a = query()
            golden.check("reference_action", core.reference_action(action, a, categories, "4"))
            golden.check("query_limit", a.limit)
    assert core.reference_action("torrents", query(), set(), "3")[0] == "denied"
    for torrents in (True, False):
        golden(core.reference_library, query(), torrents, {"books"})
        golden(core.reference_books, {"response": {"docs": [{"identifier": "test1"}]}, "results": []}, torrents, 100)
    batch = core.MtsBatch("bulk", ["one", "two"], False, True)
    nested = [{"name": "IMSI", "value": "number"}]
    for _ in range(2):
        batch.append(nested)
    assert not batch.excel and batch.result()["one"][0]["value"] == "скрыто"
    assert nested[0]["value"] == "number"
    admin = core.MtsBatch("personal", [], True, False)
    admin.append(nested)
    assert admin.result() == nested and not admin.excel
    assert core.MtsBatch("extended-account", [], False, True).excel
