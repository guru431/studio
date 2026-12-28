"""Маршруты справочников и результаты запросов без сетевого доступа и реквизитов."""
from .reference_catalogues import catalogue_query
from .reference_directory_data import archive_torrents
from .reference_lookup_requests import gutenberg_download, reference_limit, rates_params
from .reference_services import masked_fields, archive_results, book_results


def reference_http(host, mts, params, body, headers):
    options = dict(params=params, json=body, timeout=25)
    if mts:
        service = "mts"
        options["headers"] = {"Accept": "application/json", "Content-Type": "application/json", **(headers or {})}
    else:
        service = {"xmlcalendar.ru": "calendar", "isdayoff.ru": "calendar", "www.cbr.ru": "rates",
                   "archive.org": "archive", "gutendex.com": "gutenberg", "www.gutenberg.org": "gutenberg"}[host]
    return service, "GET" if body is None else "POST", options


def reference_refusal(status, missing):
    if status == 404 and missing:
        return missing, 422
    if not 200 <= status < 300:
        return f"Сервис вернул HTTP {status}", 502


def reference_period(start, end):
    return bool(start and end and 0 <= (end-start).days <= 365)


def calendar_requests(start, end):
    if not reference_period(start, end):
        raise ValueError("period")
    urls = [f"https://xmlcalendar.ru/data/ru/{year}/calendar.json" for year in range(start.year, end.year + 1)]
    params = None
    if (start.year, start.month) == (end.year, end.month):
        params = {"year": start.year, "month": start.month, "pre": 1}
    return urls, params


def rates_requests(start, end, snapshot):
    return [(code, rates_params(start, end, identifier)) for code, identifier in snapshot.items()]


def reference_library(q, torrents, categories):
    words = catalogue_query(q.query)
    if not words:
        return None
    if torrents:
        return "https://archive.org/advancedsearch.php", archive_torrents(words, q.category, categories, q.limit)
    return "https://gutendex.com/books/", {"search": words, "copyright": "false"}


def reference_books(found, torrents, limit):
    rows = (archive_results(found["response"]["docs"]) if torrents else book_results(found["results"], limit))
    return {"results": rows}


def reference_action(action, q, categories, top):
    if action.startswith("mts-"):
        return "mts", action[4:]
    if action in ("rates", "calendar", "catalogue-book"):
        return action, None
    if action in ("youtube", "video-info"):
        if action == "video-info" and q.playlist:
            return "playlist", None
        return "youtube", dict(timed=action == "youtube", info_only=action == "video-info",
                               language=q.language, fallback=q.fallback)
    if action in ("books", "torrents"):
        if action == "torrents":
            limit = reference_limit(q.category, categories, q.limit, top)
            if limit is None:
                return "denied", None
            q.limit = limit
        return "catalogue" if q.catalogues or q.search_id else "library", action == "torrents"
    if action == "book" and (url := gutenberg_download(q.number)):
        return "book", url
    return "invalid", None


class MtsBatch:
    def __init__(self, action, numbers, admin_only, excel):
        self.action, self.numbers, self.admin_only = action, numbers, admin_only
        self.excel = excel and action in ("statement", "statement-account", "extended", "extended-account")
        self.results = []

    def append(self, value):
        self.results.append(value if self.admin_only else masked_fields(value))

    def result(self):
        return dict(zip(self.numbers, self.results)) if self.action == "bulk" else self.results[0]
