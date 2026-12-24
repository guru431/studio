"""Read-only reference services. Fixed origins, bounded responses, no saved operator token."""
import asyncio
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
import re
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
    data = bytearray()
    method = "GET" if body is None else "POST"
    if auth is None:
        key = {"xmlcalendar.ru": "calendar", "isdayoff.ru": "calendar", "www.cbr.ru": "rates",
               "archive.org": "archive", "gutendex.com": "gutenberg", "www.gutenberg.org": "gutenberg"}[httpx.URL(url).host]
        outgoing = reference_routes.stream(key, method, url, params=params, json=body, timeout=25)
    else:
        outgoing = reference_routes.stream("mts", method, url, conn=SimpleNamespace(id="mts"),
                                           params=params, json=body, auth=auth,
                                   headers={"Accept": "application/json", "Content-Type": "application/json", **(headers or {})}, timeout=25)
    async with outgoing as response:
        if response.status_code == 404 and missing:
            error(missing)
        if not response.is_success:
            error(f"Сервис вернул HTTP {response.status_code}", 502)
        async for part in response.aiter_bytes():
            data.extend(part)
            if len(data) > limit:
                error("Ответ слишком большой")
    return bytes(data) if raw else json.loads(data)


def period(q):
    if not q.start or not q.end or not 0 <= (q.end - q.start).days <= 365:
        error("Укажите период до года")


def relative_period(action, q, uid):
    if not q.when:
        return
    if q.start or q.end:
        error("Выберите либо даты, либо период словами")
    today = datetime.fromtimestamp(clock.NOW(), media.user_zone(uid)).date()
    value = q.when.strip().casefold()
    if action == "rates":
        if value not in ("сегодня", "завтра", "today", "tomorrow"):
            error("Укажите «сегодня» или «завтра»")
        q.start = today + timedelta(days=int(value in ("завтра", "tomorrow")))
        return
    ru = "январь февраль март апрель май июнь июль август сентябрь октябрь ноябрь декабрь".split()
    en = "january february march april may june july august september october november december".split()
    parts = value.split()
    year = int(parts.pop()) if parts and re.fullmatch("[0-9]{4}", parts[-1]) else today.year
    if not 1 <= year <= 9999 or len(parts) > 1 or parts and parts[0] not in ru + en:
        error("Укажите год или название месяца и год")
    if parts:
        month = (ru + en).index(parts[0]) % 12 + 1
        q.start = date(year, month, 1)
        q.end = date(year, month, monthrange(year, month)[1])
    else:
        q.start, q.end = date(year, 1, 1), date(year, 12, 31)


async def xml_days(q):
    period(q)
    days = {}
    years = range(q.start.year, q.end.year + 1)
    calendars = await asyncio.gather(*(fetch(f"https://xmlcalendar.ru/data/ru/{year}/calendar.json") for year in years))
    for year, info in zip(years, calendars):
        if int(info["year"]) != year or {m["month"] for m in info["months"]} != set(range(1, 13)):
            error("Календарь на этот год недоступен")
        for month in info["months"]:
            for token in month["days"].split(","):
                day = re.fullmatch(r"([0-9]{1,2})(\*\+?|\+\*?)?", token.strip())
                if not day:
                    error("Неизвестный формат дня в календаре", 502)
                days[date(year, month["month"], int(day[1]))] = 2 if "*" in token else 1
    return days


async def calendar(q):
    period(q)
    source = "xmlcalendar.ru"
    try:
        days = await xml_days(q)
    except (httpx.HTTPError, HTTPException, TimeoutError, ValueError, KeyError, TypeError):
        year, month = q.start.year, q.start.month
        if (year, month) != (q.end.year, q.end.month):
            raise
        source = "isdayoff.ru"
        raw = await fetch("https://isdayoff.ru/api/getdata", {"year": year, "month": month, "pre": 1}, raw=True)
        codes = raw.decode("ascii").strip()
        if len(codes) != monthrange(year, month)[1] or set(codes) - set("0124"):
            error("Неизвестный формат календаря", 502)
        days = {date(year, month, i): 1 if c in "14" else 2 for i, c in enumerate(codes, 1) if c != "0"}
    dates = [q.start + timedelta(days=i) for i in range((q.end-q.start).days + 1)]
    work = [d for d in dates if days.get(d) != 1]
    short = [str(d) for d in work if days.get(d) == 2]
    months = []
    grouped = {}
    for day in dates:
        grouped.setdefault(day.strftime("%Y-%m"), []).append(days.get(day))
    for key, marked in grouped.items():
        count = len(marked) - marked.count(1)
        months.append({"month": key, "work": count, "off": marked.count(1), "short": marked.count(2),
                       "hours": float(Decimal(q.hours) * count / 5 - marked.count(2))})
    return {"source": source, "working_days": len(work), "hours": float(Decimal(q.hours) * len(work) / 5 - len(short)), "months": months,
            "short_days": short, "days_off": [str(d) for d in dates if days.get(d) == 1]}


async def rates(q):
    if q.end:
        period(q)
    when = q.end or q.start
    raw = await fetch("https://www.cbr.ru/scripts/XML_daily.asp",
                      {"date_req": when.strftime("%d/%m/%Y")} if when else None, raw=True)
    root = fromstring(raw)
    items = {v.findtext("CharCode"): v for v in root.findall("Valute")}
    aliases = {"доллар": "USD", "доллары": "USD", "евро": "EUR", "юань": "CNY", "юани": "CNY",
               "фунт": "GBP", "иена": "JPY", "иены": "JPY", "йена": "JPY", "тенге": "KZT",
               "лира": "TRY", "франк": "CHF", "дирхам": "AED", "рупия": "INR", "белорусский рубль": "BYN"}
    aliases = {v.findtext("Name").casefold(): code for code, v in items.items() if v.findtext("Name")} | aliases
    query = q.query.strip().casefold()
    if query in ("*", "все", "all") or (not query and not q.end):
        codes = list(items)
    elif not query:
        codes = [c for c in ("USD", "EUR", "CNY") if c in items]
    else:
        codes = list(dict.fromkeys(aliases.get(s, s.upper()) for s in re.split(r"\s*[,;]\s*", query)))
    if not codes or any(c not in items for c in codes):
        error("Курс не опубликован")
    def price(item):
        return {"nominal": int(item.findtext("Nominal")), "rub": item.findtext("Value")}

    if not q.end:
        return {"date": root.get("Date"), "rates": {c: price(items[c]) for c in codes}}
    if len(codes) > 10:
        error("За период выберите до 10 валют")
    series = {}
    for code in codes:
        raw = await fetch("https://www.cbr.ru/scripts/XML_dynamic.asp",
                          {"date_req1": q.start.strftime("%d/%m/%Y"), "date_req2": q.end.strftime("%d/%m/%Y"),
                           "VAL_NM_RQ": items[code].attrib["ID"]}, raw=True)
        rows = [dict(date=item.get("Date"), **price(item)) for item in fromstring(raw).findall("Record")]
        series[code] = {"rows": rows}
        if rows:
            values = [Decimal(r["rub"].replace(",", ".")) / r["nominal"] for r in rows]
            series[code].update(min=str(min(values)), max=str(max(values)), change=str(values[-1] - values[0]))
    return {"series": series}


async def library(q, torrents):
    words = " ".join(re.findall(r"[\w-]+", q.query)[:20])
    if not words:
        error("Укажите название или автора")
    if torrents:
        kinds = {"books": "mediatype:texts", "movies": "(mediatype:movies AND NOT collection:television)",
                 "series": "(mediatype:movies AND collection:television)", "audiobooks": "collection:librivoxaudio"}
        category = (kinds[q.category] if q.category != "all" else
                    "(" + " OR ".join(kinds[k] for k in sorted(library_search.allowed_categories())) + ")")
        found = await fetch("https://archive.org/advancedsearch.php", [
            ("q", f'({words}) AND {category} AND format:"Archive BitTorrent"'),
            ("fl[]", "identifier"), ("fl[]", "title"), ("rows", str(q.limit)), ("output", "json")])
        return {"results": [{"title": item.get("title", item["identifier"]),
                             "url": "https://archive.org/details/" + item["identifier"],
                             "torrent": "https://archive.org/download/{0}/{0}_archive.torrent".format(item["identifier"])}
                            for item in found["response"]["docs"] if re.fullmatch(r"[\w.-]+", item["identifier"])]}
    found = await fetch("https://gutendex.com/books/", {"search": words, "copyright": "false"})
    return {"results": [{"title": item["title"], "authors": [a["name"] for a in item["authors"]],
                         "url": "https://www.gutenberg.org/ebooks/" + str(int(item["id"])), "id": int(item["id"])}
                        for item in found["results"] if "application/epub+zip" in item["formats"]][:q.limit]}


def statement(data):
    def events(value):
        if isinstance(value, list):
            for item in value:
                yield from events(item)
        elif isinstance(value, dict):
            if "amount" in value or "type" in value and "date" in value:
                yield value
            else:
                for item in value.values():
                    yield from events(item)
    rows = list(events(data))
    if not rows:
        error("В ответе нет операций")
    columns = list(dict.fromkeys(key for row in rows for key in row))
    return office_tools.spreadsheet([columns, *[[json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
            for v in (row.get(k) for k in columns)] for row in rows]])


async def mts(action, q, request):
    admin_only = action in mts_tools.ADMIN
    if admin_only:
        auth.require_admin(request)
    if action == "codes" and q.query.strip():
        code = q.query.strip()
        key = int(code) if re.fullmatch("[0-9]{3,4}", code) else -1
        description = mts_codes.ERROR_CODES.get(key, {}).get("desc") or mts_codes.HTTP_STATUS.get(key)
        return {"code": code, "description": description or "См. справочник МТС",
                "url": "https://support.mts.ru/mts_biznes_api/opisanie-kodov-rezultatov-otvetov/kodi-oshibok-mts-biznes-api"}
    local = mts_tools.directory(action, q.query)
    if local is not None:
        return {"result": local}
    if action == "bulk":
        numbers = mts_tools.numbers(q.number.strip(), mts_tools.PHONE, 50)
        requests = [mts_tools.method("balance", q.model_copy(update={"number": n}), period) for n in numbers]
    else:
        requests = [mts_tools.method(action, q, period)]
    if not upstream.is_allowed(MTS + requests[0][0]):
        error("Администратору нужно разрешить api.mts.ru", 403)
    token = q.token.get_secret_value().strip() if q.token else ""
    if not token or not re.fullmatch(r"[!-~]+", token):
        error("Нужен токен МТС Бизнес API")
    try:
        results = []
        for route, params, body in requests:
            auth.recheck(request)
            value = await fetch(MTS + route, params, body=body, auth="Bearer " + token, headers=mts_tools.headers(action, q))
            results.append(value if admin_only else mts_tools.masked(value))
        result = dict(zip(numbers, results)) if action == "bulk" else results[0]
    except upstream.UpstreamRefused:
        error("Адрес МТС отклонён сетевой политикой Studio", 403)
    auth.recheck(request)
    if action in ("statement", "statement-account", "extended", "extended-account") and q.excel:
        return file_tools.download("statement.xlsx", await asyncio.to_thread(statement, result))
    return {"result": result}


@router.post("/reference/{action}")
async def lookup(action: str, q: Query, request: Request):
    try:
        async with asyncio.timeout(135), SLOTS:
            auth.recheck(request)
            if action.startswith("mts-"):
                return await mts(action[4:], q, request)
            if action in ("rates", "calendar"):
                relative_period(action, q, request.state.user.id)
            if action == "rates":
                return await rates(q)
            if action == "calendar":
                return await calendar(q)
            if action in ("youtube", "video-info"):
                if action == "video-info" and q.playlist:
                    return await web.playlist(q.query)
                return await web.youtube(q.query, timed=action == "youtube", info_only=action == "video-info",
                                         language=q.language, fallback=q.fallback)
            if action == "torrents":
                categories = library_search.allowed_categories()
                if not categories or q.category != "all" and q.category not in categories:
                    error("Категория не разрешена для поиска", 403)
                top = os.getenv("STUDIO_TORRENT_MAX", "")
                if top.isascii() and top.isdigit() and len(top) <= 2 and int(top) > 0:
                    q.limit = min(q.limit, int(top))
            if action == "catalogue-book" or (action in ("books", "torrents") and (q.catalogues or q.search_id)):
                try:
                    if action == "catalogue-book":
                        fmt, body = await library_search.download(request.state.user.id, q.search_id, q.row)
                        data = file_tools.download("book." + fmt, body)
                    else:
                        data = await library_search.lookup(request.state.user.id, q, action == "torrents")
                except (ValueError, KeyError, upstream.UpstreamRefused):
                    error("Проверьте код поиска, запрос и доступные каталоги")
                auth.recheck(request)
                return data
            if action in ("books", "torrents"):
                result = await library(q, action == "torrents")
                if action == "torrents":
                    result["search_id"] = library_search.remember(request.state.user.id, result["results"])
                return result
            if action == "book" and re.fullmatch("[0-9]{1,8}", q.number):
                data = await fetch(f"https://www.gutenberg.org/cache/epub/{q.number}/pg{q.number}-images.epub",
                                   raw=True, limit=documents.DOC_MAX, missing="Проверьте номер книги")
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
