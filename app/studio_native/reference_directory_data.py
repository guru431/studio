"""Ответы и параметры справочных сервисов."""
import re
from urllib.parse import parse_qs, quote, urlsplit

from .reference_services import rate_codes, rate_series


def _price(item):
    return {"nominal": int(item.findtext("Nominal")), "rub": item.findtext("Value")}


def rate_snapshot(root, query, period):
    items = {v.findtext("CharCode"): v for v in root.findall("Valute")}
    names = {code: item.findtext("Name") for code, item in items.items()}
    codes = rate_codes(names, query, period)
    if not codes:
        return "Курс не опубликован", {}
    if not period:
        return None, {"date": root.get("Date"), "rates": {c: _price(items[c]) for c in codes}}
    if len(codes) > 10:
        return "За период выберите до 10 валют", {}
    return None, {code: items[code].attrib["ID"] for code in codes}


def rate_history(root):
    rows = [dict(date=item.get("Date"), **_price(item)) for item in root.findall("Record")]
    return rate_series(rows)


def mts_code(query, errors, statuses):
    code = query.strip()
    key = int(code) if re.fullmatch("[0-9]{3,4}", code) else -1
    description = errors.get(key, {}).get("desc") or statuses.get(key)
    return {"code": code, "description": description or "См. справочник МТС",
            "url": "https://support.mts.ru/mts_biznes_api/opisanie-kodov-rezultatov-otvetov/kodi-oshibok-mts-biznes-api"}


def archive_books(query):
    params = [("q", "(" + query + ") AND mediatype:texts"), ("rows", "75"), ("output", "json")]
    params += [("fl[]", name) for name in ("title", "identifier", "creator", "language", "format", "date",
                                          "year", "access-restricted-item", "item_size")]
    return params


def archive_torrents(query, category, allowed, limit):
    kinds = {"books": "mediatype:texts", "movies": "(mediatype:movies AND NOT collection:television)",
             "series": "(mediatype:movies AND collection:television)", "audiobooks": "collection:librivoxaudio"}
    category = (kinds[category] if category != "all" else
                "(" + " OR ".join(kinds[k] for k in sorted(allowed)) + ")")
    return [("q", f'({query}) AND {category} AND format:"Archive BitTorrent"'),
            ("fl[]", "identifier"), ("fl[]", "title"), ("rows", str(limit)), ("output", "json")]


def catalogue_categories(configured):
    kinds = {"movies", "series", "books", "audiobooks"}
    return kinds if configured is None else kinds.intersection(configured.split(","))


def catalogue_quota(user):
    if "downloads_limit" in user:
        return max(0, int(user["downloads_limit"]) - int(user.get("downloads_today", 0)))
    return None


def catalogue_expire(searches, now):
    for key in list(searches):
        if searches[key][0] <= now:
            del searches[key]
    while len(searches) >= 256:
        searches.popitem(last=False)


def torrent_target(items, number):
    if not 1 <= number <= len(items):
        raise ValueError()
    item = items[number-1]
    if item.get("private"):
        raise ValueError()
    if magnet := item.get("magnet"):
        return magnet.split("&", 1)[0], None
    url = item.get("torrent") or item.get("_torrent")
    if not url:
        raise ValueError()
    return None, url


def torrent_content(raw):
    return raw.startswith(b"d") and raw.endswith(b"e") and b"4:infod" in raw


def archive_book_path(files, fmt, key):
    name = next((f["name"] for f in files if f.get("name", "").lower().endswith("."+fmt)
                 and not f.get("private") and "/" not in f["name"]), None)
    if not name:
        raise ValueError()
    return "/download/" + key + "/" + quote(name, safe="")


def catalogue_href(links, key):
    for href in links:
        url = urlsplit(href)
        if url.path.split("/")[-1] == "get.php" and parse_qs(url.query).get("md5", [""])[0].lower() == key:
            return href
    raise ValueError()
