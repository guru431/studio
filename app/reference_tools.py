"""Read-only reference services. Fixed origins, bounded responses, no saved operator token."""
import asyncio
from datetime import date, datetime
import os
from types import SimpleNamespace

from defusedxml.ElementTree import fromstring
from fastapi import APIRouter, HTTPException, Request
import httpx
from pydantic import BaseModel, Field, SecretStr

import auth
import clock
import documents
import media
import file_tools
import library_search
import mts_codes
import mts_tools
import office_tools
import office_preview
import reference_routes
import upstream
import web
from studio_native import core

router = APIRouter(prefix="/api/my-files/tools")
MTS = "https://api.mts.ru/b2b/v1/"
SLOTS = asyncio.Semaphore(4)


class Query(BaseModel):
    query: str = Field("", max_length=2048)
    start: date | None = None
    end: date | None = None
    number: str = Field("", max_length=16000)
    page: int = Field(1, ge=1, le=1_000_000)
    page_size: int = Field(100, ge=1, le=1000)
    token: SecretStr | None = Field(default=None, max_length=8192)
    when: str = Field("", max_length=40)
    hours: int = Field(40, ge=5, le=40)
    excel: bool = False
    fallback: bool = False
    playlist: bool = False
    language: str = Field("", pattern=r"^([a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8}){0,3})?$")
    limit: int = Field(25, ge=1, le=25)
    category: str = Field("all", pattern="^(all|books|movies|series|audiobooks)$")
    catalogues: bool = False
    trackers: str = Field("", max_length=300)
    search_id: str = Field("", pattern="^([a-z0-9]{12})?$")
    row: int = Field(1, ge=1, le=25)
    book_format: str = Field("epub", pattern="^(epub|fb2|mobi|azw3|pdf|djvu|txt|doc|docx|rtf)$")


def error(message, status=422):
    raise HTTPException(status, {"code": "reference", "message": message})


async def fetch(url, params=None, *, body=None, auth=None, raw=False, limit=4 << 20, missing=None, headers=None):
    data = core.BoundedBody(limit)
    host = httpx.URL(url).host if auth is None else ""
    service, method, options = core.reference_http(host, auth is not None, params, body, headers)
    if auth is not None:
        options.update(conn=SimpleNamespace(id="mts"), auth=auth)
    async with reference_routes.stream(service, method, url, **options) as response:
        if issue := core.reference_refusal(response.status_code, missing):
            error(*issue)
        async for part in response.aiter_bytes():
            if not data.append(part):
                error("Ответ слишком большой")
    return data.take() if raw else core.json_decode(data.take())


def period(q):
    if not core.reference_period(q.start, q.end):
        error("Укажите период до года")


def relative_period(action, q, uid):
    if not q.when:
        return
    if q.start or q.end:
        error("Выберите либо даты, либо период словами")
    today = datetime.fromtimestamp(clock.NOW(), media.user_zone(uid)).date()
    try:
        q.start, q.end = core.relative_dates(action, q.when, today)
    except ValueError as exc:
        error(str(exc))


async def xml_days(q, urls):
    calendars = await asyncio.gather(*(fetch(url) for url in urls))
    try:
        return core.calendar_days(q.start.year, calendars)
    except ValueError as exc:
        if exc.args == ("calendar_year",):
            error("Календарь на этот год недоступен")
        if exc.args == ("calendar_day",):
            error("Неизвестный формат дня в календаре", 502)
        raise


async def calendar(q):
    period(q)
    urls, fallback = core.calendar_requests(q.start, q.end)
    source = "xmlcalendar.ru"
    try:
        days = await xml_days(q, urls)
    except (httpx.HTTPError, HTTPException, TimeoutError, ValueError, KeyError, TypeError):
        if fallback is None:
            raise
        source = "isdayoff.ru"
        raw = await fetch("https://isdayoff.ru/api/getdata", fallback, raw=True)
        codes = raw.decode("ascii").strip()
        try:
            days = core.day_codes(fallback["year"], fallback["month"], codes)
        except ValueError:
            error("Неизвестный формат календаря", 502)
    return core.calendar_report(q.start, q.end, q.hours, days, source)


async def rates(q):
    if q.end:
        period(q)
    raw = await fetch("https://www.cbr.ru/scripts/XML_daily.asp", core.rates_params(q.start, q.end, None), raw=True)
    problem, snapshot = core.rate_snapshot(fromstring(raw), q.query, bool(q.end))
    if problem:
        error(problem)
    if not q.end:
        return snapshot
    series = {}
    for code, params in core.rates_requests(q.start, q.end, snapshot):
        raw = await fetch("https://www.cbr.ru/scripts/XML_dynamic.asp", params, raw=True)
        series[code] = core.rate_history(fromstring(raw))
    return {"series": series}


async def library(q, torrents):
    query = core.reference_library(q, torrents, library_search.allowed_categories() if torrents else None)
    if query is None:
        error("Укажите название или автора")
    return core.reference_books(await fetch(*query), torrents, q.limit)


def statement(data):
    rows = core.statement_rows(data)
    if not rows:
        error("В ответе нет операций")
    return office_tools.spreadsheet(rows)


async def mts(action, q, request):
    admin_only = action in mts_tools.ADMIN
    if admin_only:
        auth.require_admin(request)
    if action == "codes" and q.query.strip():
        return core.mts_code(q.query, mts_codes.ERROR_CODES, mts_codes.HTTP_STATUS)
    local = mts_tools.directory(action, q.query)
    if local is not None:
        return {"result": local}
    try:
        numbers, requests = core.mts_requests(action, q, period)
    except ValueError as exc:
        error(str(exc))
    if not upstream.is_allowed(MTS + requests[0][0]):
        error("Администратору нужно разрешить api.mts.ru", 403)
    token = core.mts_credential(q.token.get_secret_value() if q.token else "")
    if token is None:
        error("Нужен токен МТС Бизнес API")
    try:
        results = core.MtsBatch(action, numbers, admin_only, q.excel)
        for route, params, body in requests:
            auth.recheck(request)
            value = await fetch(MTS + route, params, body=body, auth="Bearer " + token, headers=mts_tools.headers(action, q))
            results.append(value)
        result = results.result()
    except upstream.UpstreamRefused:
        error("Адрес МТС отклонён сетевой политикой Studio", 403)
    auth.recheck(request)
    if results.excel:
        return file_tools.download("statement.xlsx", await asyncio.to_thread(statement, result))
    return {"result": result}


@router.post("/reference/{action}")
async def lookup(action: str, q: Query, request: Request):
    try:
        async with asyncio.timeout(135), SLOTS:
            auth.recheck(request)
            categories = library_search.allowed_categories() if action == "torrents" else None
            route, arg = core.reference_action(action, q, categories, os.getenv("STUDIO_TORRENT_MAX", ""))
            if route == "mts":
                return await mts(arg, q, request)
            if route in ("rates", "calendar"):
                relative_period(route, q, request.state.user.id)
                return await (rates(q) if route == "rates" else calendar(q))
            if route == "playlist":
                return await web.playlist(q.query)
            if route == "youtube":
                return await web.youtube(q.query, **arg)
            if route == "denied":
                error("Категория не разрешена для поиска", 403)
            if route in ("catalogue-book", "catalogue"):
                try:
                    if route == "catalogue-book":
                        fmt, body = await library_search.download(request.state.user.id, q.search_id, q.row)
                        data = file_tools.download("book." + fmt, body)
                    else:
                        data = await library_search.lookup(request.state.user.id, q, arg)
                except (ValueError, KeyError, upstream.UpstreamRefused):
                    error("Проверьте код поиска, запрос и доступные каталоги")
                auth.recheck(request)
                return data
            if route == "library":
                result = await library(q, arg)
                if arg:
                    result["search_id"] = library_search.remember(request.state.user.id, result["results"])
                return result
            if route == "book":
                data = await fetch(arg, raw=True, limit=documents.DOC_MAX, missing="Проверьте номер книги")
                if data.startswith(b"PK"):
                    auth.recheck(request)
                    if q.book_format != "epub":
                        data = await office_preview.convert(data, ".epub", "." + q.book_format)
                        auth.recheck(request)
                    return file_tools.download("book." + q.book_format, data)
            error("Проверьте запрос")
    except office_preview.PreviewError:
        error("конвертер недоступен или файл не удалось обработать")
    except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        error("Сервис не ответил или вернул данные в неизвестном формате", 502)
    except (web.ToolError, documents.DocumentError) as exc:
        error(str(exc))
