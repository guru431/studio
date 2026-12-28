"""Разбор выдачи поисковых инструментов, страниц и ответов каталога."""
import json
from urllib.parse import urljoin

from defusedxml.ElementTree import fromstring
from lxml import html

from .reference_catalogues import catalogue_query, catalogue_trackers
from .reference_directory_data import archive_book_path, catalogue_href
from .reference_reader import html_source, read_limit
from .reference_search_results import exa_error
from .reference_web_requests import catalogue_items


def exa_response(raw, status, bad_key):
    unavailable = "Exa недоступен с сервера студии"
    try:
        data = json.loads(raw)
    except ValueError:
        return unavailable, None
    if status != 200:
        return exa_error(data, status, bad_key), None
    if not isinstance(data, dict):
        return unavailable, None
    return None, data


def youtube_metadata(raw, playlist, error):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        if not playlist and isinstance(exc, RecursionError):
            raise
        data = None
    if not isinstance(data, dict):
        raise error("список роликов не получен" if playlist else "субтитры не получены")
    return data


def _html(raw, encoding):
    return html.document_fromstring(raw, parser=html.HTMLParser(encoding=encoding, no_network=True))


def web_content(raw, kind, encoding, ignored):
    if kind == "text/plain":
        return "", raw.decode(encoding or "utf-8", errors="replace")
    return html_source(_html(raw, encoding), ignored)


def web_redirect(url, status, headers, redirects):
    if status in redirects and (location := headers.get("location")):
        return urljoin(url, location).split("#", 1)[0]


def web_limits(args, search, kinds, maximum, error):
    limit = read_limit(args, search, not search or kinds is None or "page" in kinds, maximum)
    if limit is None:
        raise error("Можно прочитать от одной до пяти страниц при включённом чтении" if search else "Проверьте предел символов")
    return limit


def web_failure(kind, param, value, reason):
    if reason is None:
        return {"kind": kind, "provider": "ddgs", param: value,
                "error": "DDGS недоступен или ничего не нашёл — для резерва задайте ключ Exa"}
    return {"kind": kind, param: value, "error": reason}


def web_cached_page(url, cache, result, limit):
    if result is None:
        if cache is not None and url in cache:
            return cache[url].copy()
        return None
    if cache is not None and len(cache) < limit:
        cache[url] = result.copy()
    return result


def catalogue_payload(source, raw):
    if source == "libgen":
        data = _html(raw, "utf-8")
    elif source == "flibusta":
        data = fromstring(raw)
    else:
        data = json.loads(raw)
    return catalogue_items(source, data), (data.get("user") or {}) if source == "zlib" else None


def catalogue_download_request(source, key, cookie):
    if source == "archive":
        return "/metadata/" + key, {}
    if source == "libgen":
        return "/ads.php", {"params": {"md5": key}}
    if source == "zlib" and cookie:
        return "/eapi" + key + "/file", {"cookie": cookie}
    if source != "flibusta":
        raise ValueError()


def catalogue_download_link(source, key, fmt, raw, route):
    if source == "archive":
        return archive_book_path(json.loads(raw)["files"], fmt, key)
    if source == "libgen":
        tree = _html(raw, "utf-8")
        return route(source, catalogue_href(tree.xpath(".//a/@href"), key))
    if source == "zlib":
        result = json.loads(raw)
        if result.get("success") == 1:
            return route(source, result["file"]["downloadLink"])
    raise ValueError()


def catalogue_targets(q, torrent, books, enabled):
    query = catalogue_query(q.query)
    if not query:
        raise ValueError()
    sources = catalogue_trackers(q.trackers, enabled) if torrent else books
    if not sources:
        raise ValueError()
    return query, sources
