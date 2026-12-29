"""Подготовка области поиска и дат по часовому поясу учётки."""
from datetime import datetime, timedelta
import unicodedata
from zoneinfo import ZoneInfo

from .reference_device_updates import account_timezone
from .reference_history_listing import history_find


def search_interval(since, until, zone, years, words, error):
    def day(value):
        try:
            result = datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            raise error(422, {"code": "invalid", "message": "неверные данные запроса"}) from None
        if not years[0] <= result.year <= years[1]:
            raise error(422, {"code": "invalid", "message": words})
        return result.replace(tzinfo=zone)
    return (day(since).timestamp() if since else None,
            (day(until) + timedelta(days=1)).timestamp() if until else None)


def search_request(db, request, body, rules, access, clauses, display):
    from .reference import fts_query
    limit, years, words, empty = rules
    project, hidden, error = access
    uid = request.state.user.id
    match = fts_query(unicodedata.normalize("NFC", body.q), limit, False)
    can_edit = False
    if body.project_id is not None:
        record = project(uid, body.project_id)
        if not match:
            return None
        can_edit = record["role"] != "viewer"
    elif not match and not (body.section or body.model or body.since or body.until):
        raise error(400, empty)
    blocked = sorted(hidden(request.state.digest))
    if body.since and body.until and body.since > body.until:
        raise error(422, {"code": "invalid", "message": "Конечная дата должна быть не раньше начальной."})
    interval = None, None
    if body.since or body.until:
        zone = ZoneInfo(account_timezone(db, uid))
        interval = search_interval(body.since, body.until, zone, years, words, error)
    return history_find(db, uid, body, match, (can_edit, blocked, interval), clauses, display)
