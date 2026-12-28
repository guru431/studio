"""Вход и ответы календаря, курсов, каталога и МТС."""
from urllib.parse import urljoin, urlsplit

from .reference_calendar import calendar_days, day_codes, relative_dates
from .reference_catalogue_routes import catalogue_headers
from .reference_directory_data import mts_code, rate_snapshot
from .reference_directory_requests import rates_requests
from .reference_lookup_requests import mts_directory
from .reference_server_fields import service_proxy, lookup_route


def reference_timespan(action, q, today):
    if not q.when:
        return
    if q.start or q.end:
        raise ValueError("Выберите либо даты, либо период словами")
    q.start, q.end = relative_dates(action, q.when, today())


def reference_calendar(year, calendars, error):
    try:
        return calendar_days(year, calendars)
    except ValueError as exc:
        if exc.args == ("calendar_year",):
            error("Календарь на этот год недоступен")
        if exc.args == ("calendar_day",):
            error("Неизвестный формат дня в календаре", 502)
        raise


def reference_day_codes(raw, fallback, error):
    codes = raw.decode("ascii").strip()
    try:
        return day_codes(fallback["year"], fallback["month"], codes)
    except ValueError:
        error("Неизвестный формат календаря", 502)
        raise


def reference_rates(root, q):
    problem, snapshot = rate_snapshot(root, q.query, bool(q.end))
    if problem or not q.end:
        return problem, snapshot, None
    return None, {"series": {}}, rates_requests(q.start, q.end, snapshot)


def mts_local(action, query, codes):
    if action == "codes" and query.strip():
        return mts_code(query, codes.ERROR_CODES, codes.HTTP_STATUS)
    local = mts_directory(action, query, codes)
    if local is not None:
        return {"result": local}


def gutenberg_file(data, format):
    if data.startswith(b"PK"):
        return "book." + format, None if format == "epub" else "." + format


def reference_proxy(value, allowed):
    if not service_proxy(urlsplit(value)) or not allowed(value):
        raise ValueError("unavailable service proxy")
    return value


def reference_route(service, env, options, prepared):
    route = lookup_route(env.get("STUDIO_ROUTE_" + service.upper(), "direct"))
    if not prepared:
        options["follow_redirects"] = False
    return route


def catalogue_channel(source, route, cookie, download, api_key, form, params):
    headers = catalogue_headers(source, route, cookie, download, api_key)
    return "POST" if form else "GET", dict(headers=headers, data=form, params=params, timeout=20)


def catalogue_redirect(url, response, download, redirects):
    if download and response.is_redirect and redirects > 0 and response.headers.get("location"):
        return urljoin(url, response.headers["location"])
