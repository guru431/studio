"""Read-only reference services. Fixed origins, bounded responses, no saved operator token."""
import asyncio
from datetime import date, timedelta
from decimal import Decimal
import json
import re
from types import SimpleNamespace

from defusedxml.ElementTree import fromstring
from fastapi import APIRouter, HTTPException, Request
import httpx
from pydantic import BaseModel, Field, SecretStr

import auth
import documents
import file_tools
import office_tools
import office_preview
import state
import upstream
import web

router = APIRouter(prefix="/api/my-files/tools")
MTS = "https://api.mts.ru/b2b/v1/"
CODES = {"1001": "Ошибка чтения данных токена", "1002": "Метод API не найден", "1004": "Токен недействителен",
         "1005": "Не удалось разобрать токен", "1006": "Не удалось прочитать тело", "1007": "Ошибка запроса",
         "1008": "Нет контекста обработки", "1010": "Нет активной подписки на метод",
         "1011": "Лимит запросов исчерпан", "1012": "Ошибка ограничения частоты", "1013": "Токен истёк",
         "1014": "Отказ в авторизации", "1016": "Перенаправление", "1017": "Запрос отменён",
         "401": "Требуется авторизация", "403": "Недостаточно прав", "429": "Превышена частота запросов"}
SLOTS = asyncio.Semaphore(4)


class Query(BaseModel):
    query: str = Field("", max_length=2048)
    start: date | None = None
    end: date | None = None
    number: str = Field("", max_length=32)
    token: SecretStr | None = Field(default=None, max_length=8192)
    hours: int = Field(40, ge=5, le=40)
    excel: bool = False
    language: str = Field("", pattern=r"^([a-zA-Z]{2,3}(-[a-zA-Z0-9]{2,8}){0,3})?$")
    limit: int = Field(25, ge=1, le=25)
    category: str = Field("all", pattern="^(all|books|movies|series)$")
    book_format: str = Field("epub", pattern="^(epub|fb2|mobi|azw3|pdf|txt|docx|rtf)$")


def error(message, status=422):
    raise HTTPException(status, {"code": "reference", "message": message})


async def fetch(url, params=None, *, body=None, auth=None, raw=False, limit=4 << 20, missing=None):
    data = bytearray()
    method = "GET" if body is None else "POST"
    if auth is None:
        outgoing = state.HTTP.stream(method, url, params=params, json=body, follow_redirects=False, timeout=25)
    else:
        outgoing = upstream.stream(SimpleNamespace(id="mts"), method, url, params=params, json=body, auth=auth,
                                   headers={"Accept": "application/json", "Content-Type": "application/json"}, timeout=25)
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


async def calendar(q):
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
    return {"working_days": len(work), "hours": float(Decimal(q.hours) * len(work) / 5 - len(short)), "months": months,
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
        category = {"books": "mediatype:texts", "movies": "mediatype:movies",
                    "series": "(mediatype:movies AND collection:television)",
                    "all": "(mediatype:movies OR mediatype:texts)"}[q.category]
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


def mts_method(action, q):
    n = q.number.strip()
    if action == "structure":
        return "Service/HierarchyStructure", {}, None
    if action == "status":
        period(q)
        if not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", q.query):
            error("Проверьте EventID или messageId")
        return "Product/CheckRequestStatusByUUID", {}, {
            "relatedParty": [{"characteristic": []}, {"id": q.query}],
            "validFor": {"startDateTime": f"{q.start}T00:00:00", "endDateTime": f"{q.end}T23:59:59"}}
    if action in ("delivery", "promise"):
        if not re.fullmatch("[0-9]{12}", n):
            error("Лицевой счёт — 12 цифр")
        if action == "promise":
            return "Payment/PromisedPaymentParams", {"account": n}, None
        return "Bills/DocumentDeliveryMethodByAccount", {"accountNo": n, "productRelationship.productLine.name": "BillDeliveries",
                "customer.relatedParty.characteristic.name": "Activate", "customer.relatedParty.characteristic.value": "true"}, None
    if not re.fullmatch("7[0-9]{10}", n):
        error("Номер телефона — 11 цифр с 7")
    if action == "balance":
        return "Bills/CheckBalanceByMSISDN", {"fields": "MOAF", "characteristic.name": "MSISDN",
                                               "characteristic.value": n}, None
    if action == "packages":
        return "Bills/ValidityInfo", {"fields": "MOAF,forisCounters,h2oProfile,ReturnServices",
                "customerAccount.accountNo": n, "customerAccount.productRelationship.product.productLine.name": "Counters"}, None
    if action == "charges":
        return "Bills/CheckCharges", {}, [{"id": n}]
    if action in ("payments", "statement"):
        period(q)
        if action == "payments":
            return "Bills/PaymentHistoryByMSISDN", {"msisdn": n, "dateFrom": f"{q.start}T00:00:00Z",
                                                    "dateTo": f"{q.end}T23:59:59Z"}, None
        return "Bills/BillingStatementByMSISDN", {"msisdn": n, "startDateTime": f"{q.start}T00:00:00Z",
                                                  "endDateTime": f"{q.end}T23:59:59Z"}, None
    if action == "plan":
        return "Product/BillPlanInfo", {"productCharacteristic.name": "MSISDN", "productCharacteristic.value": n,
                "productLine.name": "MobileConnectivity", "fields": "productCharacteristic,place.role,place.externalID,"
                "productOffering.name,productOffering.href,productOffering.externalID,productOffering.validFor,"
                "TariffProductWithRegionalTariff,RegionalTariffInfo"}, None
    if action in ("services", "blocks"):
        return "Product/ProductInfo", {"category.name": "MobileConnectivity", "marketSegment.characteristic.name": "MSISDN",
                "marketSegment.characteristic.value": n, "productOffering.actionAllowed": "none", "applyTimeZone": "true",
                "productOffering.productSpecification.productSpecificationType.name": "block" if action == "blocks" else "service"}, None
    error("Нет такого метода")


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


async def mts(action, q):
    if action == "codes":
        return {"code": q.query, "description": CODES.get(q.query.strip(), "См. справочник МТС"),
                "url": "https://support.mts.ru/mts_biznes_api/opisanie-kodov-rezultatov-otvetov/kodi-oshibok-mts-biznes-api"}
    route, params, body = mts_method(action, q)
    if not upstream.is_allowed(MTS + route):
        error("Администратору нужно разрешить api.mts.ru", 403)
    token = q.token.get_secret_value().strip() if q.token else ""
    if not token or not re.fullmatch(r"[!-~]+", token):
        error("Нужен токен МТС Бизнес API")
    try:
        result = await fetch(MTS + route, params, body=body, auth="Bearer " + token)
    except upstream.UpstreamRefused:
        error("Адрес МТС отклонён сетевой политикой Studio", 403)
    if action == "statement" and q.excel:
        return file_tools.download("statement.xlsx", await asyncio.to_thread(statement, result))
    return {"result": result}


@router.post("/reference/{action}")
async def lookup(action: str, q: Query, request: Request):
    try:
        async with asyncio.timeout(135), SLOTS:
            auth.recheck(request)
            if action.startswith("mts-"):
                return await mts(action[4:], q)
            if action == "rates":
                return await rates(q)
            if action == "calendar":
                return await calendar(q)
            if action in ("youtube", "video-info"):
                return await web.youtube(q.query, timed=action == "youtube", info_only=action == "video-info",
                                         language=q.language)
            if action in ("books", "torrents"):
                return await library(q, action == "torrents")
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
