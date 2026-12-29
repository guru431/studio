"""Подготовка справочных запросов, проверка роли для МТС и выдача выбранного файла каталога."""
from .reference_catalogue_routes import catalogue_response, catalogue_unpacked
from .reference_catalogues import book_content
from .reference_directory_replies import catalogue_redirect
from .reference_directory_requests import reference_action
from .reference_directory_search import reference_phone_requests
from .reference_services import statement_rows
from .reference_web_responses import catalogue_targets


def reference_dispatch(action, q, request, top, checks):
    categories, period, error = checks
    enabled = categories() if action == "torrents" else None
    route, arg = reference_action(action, q, enabled, top)
    if route == "denied":
        error("Категория не разрешена для поиска", 403)
    if route in ("rates", "calendar"):
        period(route, q, request.state.user.id)
    return route, arg


def reference_mobile(action, q, request, base, tools, admin, checks):
    admin_only = action in tools.ADMIN
    if admin_only:
        admin(request)
    local = tools.directory(action, q.query)
    if local is not None:
        return local, None
    numbers, requests, credential = reference_phone_requests(action, q, base, checks)
    return None, (numbers, requests, credential, admin_only)


def reference_statement(data, spreadsheet, error):
    rows = statement_rows(data)
    if not rows:
        error("В ответе нет операций")
    return spreadsheet(rows)


def catalogue_search_plan(uid, q, torrent, books, enabled, recall):
    if q.search_id:
        rows = recall(uid, q.search_id, torrent)
        return catalogue_response(rows, q.search_id, [], None), None, []
    query, sources = catalogue_targets(q, torrent, books, enabled)
    tasks = [(s, query, q.category) if torrent else (s, query, q.book_format, uid) for s in sources]
    return None, sources, tasks


def catalogue_checked_file(fmt, raw, unpack):
    if raw.startswith(b"PK") and fmt not in ("epub", "docx"):
        raw = catalogue_unpacked(unpack("book.zip", raw), fmt)
    if not book_content(fmt, raw):
        raise ValueError()
    return fmt, raw


def catalogue_response_route(url, response, download, redirects, limit):
    target = catalogue_redirect(url, response, download, redirects)
    if target is not None:
        return target, {"download": True, "limit": limit, "redirects": redirects - 1}
    response.raise_for_status()
