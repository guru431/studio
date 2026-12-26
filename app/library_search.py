"""Opt-in catalogues. No user-supplied network destinations, tokens, or arbitrary download URLs."""
import asyncio
from collections import OrderedDict
import json
import os
import re
import secrets
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from defusedxml.ElementTree import fromstring
from lxml import html
import httpx

import clock
import documents
import reference_routes
import upstream

SEARCHES = OrderedDict()
BOOKS = ("archive", "flibusta", "libgen", "zlib")
CATALOG = SimpleNamespace(id="catalogue")
FORMATS = {"epub", "pdf", "djvu", "fb2", "mobi", "azw3", "doc", "docx", "txt", "rtf"}


def origin(source):
    if source not in (*BOOKS, "jackett"):
        raise ValueError()
    setting = "STUDIO_JACKETT_URL" if source == "jackett" else "STUDIO_BOOK_" + source.upper() + "_URL"
    host = os.getenv(setting, "https://archive.org" if source == "archive" else "").rstrip("/")
    parts = urlsplit(host)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise ValueError()
    return host


def zlib_user(uid):
    try:
        account = json.loads(os.getenv("STUDIO_BOOK_ZLIB_ACCOUNTS", "{}"))[str(uid)]
        user, key = account["userid"], account["key"]
        if re.fullmatch("[0-9]{1,24}", user) and re.fullmatch("[0-9a-zA-Z_-]{8,256}", key):
            return f"remix_userid={user}; remix_userkey={key}"
    except (ValueError, KeyError, TypeError):
        pass
    return ""


def file_route(source, link):
    base = origin(source)
    path = unquote(urlsplit(link).path)
    if ".." in path.split("/") or "\\" in path:
        raise ValueError()
    parts = urlsplit(urljoin(base + "/", link))
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.fragment
            or ".." in parts.path.split("/") or "\\" in link):
        raise ValueError()
    permitted = {urlsplit(base).netloc}
    permitted.update(s.strip().lower() for s in os.getenv("STUDIO_BOOK_" + source.upper() + "_FILES", "").split(","))
    if parts.netloc.lower() not in permitted:
        raise ValueError()
    return parts.geturl()


async def request(source, route, *, params=None, form=None, limit=4 << 20, cookie="", download=False, redirects=3):
    headers = {}
    if source == "jackett":
        headers["X-Api-Key"] = os.environ["STUDIO_JACKETT_KEY"]
    if cookie and source == "zlib" and route.startswith("/eapi/") and not download:
        headers["Cookie"] = cookie
    url = file_route(source, route) if download else origin(source) + route
    async with reference_routes.stream(source, "POST" if form else "GET", url, conn=CATALOG,
                                       headers=headers, data=form, params=params, timeout=20) as res:
        if download and res.is_redirect and redirects > 0 and res.headers.get("location"):
            return await request(source, urljoin(url, res.headers["location"]), download=True, limit=limit, redirects=redirects-1)
        res.raise_for_status()
        result = bytearray()
        async for part in res.aiter_bytes():
            if len(result) + len(part) > limit:
                raise ValueError()
            result.extend(part)
        return bytes(result)


def short(value):
    if isinstance(value, list):
        return ", ".join(map(str, value[:4]))[:300]
    return " ".join(str(value or "").split())[:300]


async def books(source, query, fmt, uid):
    base = origin(source)
    rows = []
    quota = None

    def add(title, author, year, lang, size, path, file=""):
        rows.append({"title": short(title), "authors": [short(author)], "year": short(year)[:4],
                     "language": short(lang), "format": fmt, "size": short(size), "source": source,
                     "url": base + path, "available": bool(file), "_file": file})

    if source == "libgen":
        raw = await request(source, "/index.php", params={"req": query, "res": 25})
        tree = html.document_fromstring(raw, parser=html.HTMLParser(no_network=True, encoding="utf-8"))
        table, = tree.xpath('//table[@id="tablelibgen"]')
        for row in table.xpath(".//tr")[:100]:
            cells = row.xpath("./td")
            if len(cells) >= 9 and cells[7].text_content().strip().lower() == fmt:
                book = re.search("md5=([a-fA-F0-9]{32})", " ".join(cells[8].xpath(".//a/@href")))
                if book:
                    add(*(cells[i].text_content() for i in (0, 1, 3, 4, 6)), "/ads.php?md5=" + book[1], book[1].lower())
    elif source == "flibusta":
        raw = await request(source, "/opds/search", params={"searchType": "books", "searchTerm": query})
        feed = fromstring(raw)
        if not feed.tag.endswith("}feed"):
            raise ValueError()
        for item in feed.findall("{*}entry")[:100]:
            for link in item.findall("{*}link"):
                match = re.fullmatch(r"/b/([0-9]+)/(\w+)(?:/opds)?", link.get("href", ""))
                if not match or "acquisition" not in link.get("rel", ""):
                    continue
                ext = match[2]
                if ext == "download":
                    ext = link.get("type", "").split("/")[-1].split("+")[0]
                if ext == fmt:
                    add(item.findtext("{*}title"), item.findtext("{*}author/{*}name"), item.findtext("{*}issued"),
                        item.findtext("{*}language"), link.get("length"), "/b/" + match[1], link.get("href"))
                    break
    elif source == "zlib":
        cookie = zlib_user(uid)
        data = json.loads(await request(source, "/eapi/book/search", cookie=cookie, form={
            "message": query, "limit": 25, "extensions[]": fmt}))
        for item in data["books"][:25]:
            path = f"/book/{item['id']}/{item['hash']}"
            if item.get("extension", "").lower() == fmt and re.fullmatch(r"/book/[0-9]+/[a-zA-Z0-9]+", path):
                add(item["title"], item.get("author"), item.get("year"), item.get("language"),
                    item.get("filesizeString") or item.get("filesize"), path, path if cookie else "")
        user = data.get("user") or {}
        if cookie and "downloads_limit" not in user:
            try:
                profile = json.loads(await request(source, "/eapi/user/profile", cookie=cookie))
                user = profile.get("user") or {}
            except (ValueError, KeyError, AttributeError, upstream.UpstreamRefused, httpx.HTTPError):
                user = {}
        if "downloads_limit" in user:
            quota = max(0, int(user["downloads_limit"]) - int(user.get("downloads_today", 0)))
    else:
        params = [("q", "(" + query + ") AND mediatype:texts"), ("rows", "75"), ("output", "json")]
        params += [("fl[]", name) for name in ("title", "identifier", "creator", "language", "format", "date",
                                              "year", "access-restricted-item", "item_size")]
        found = json.loads(await request(source, "/advancedsearch.php", params=params))
        for item in found["response"]["docs"][:75]:
            key = item["identifier"]
            if (not re.fullmatch(r"[\w-][\w.-]*", key) or str(item.get("access-restricted-item")).lower() == "true"
                    or fmt not in str(item.get("format", "")).lower()):
                continue
            add(item["title"], item.get("creator"), item.get("year") or item.get("date"), item.get("language"),
                item.get("item_size"), "/details/" + key, key)
    return rows, quota


def allowed_categories():
    kinds = {"movies", "series", "books", "audiobooks"}
    configured = os.getenv("STUDIO_TORRENT_CATEGORIES")
    return kinds if configured is None else kinds.intersection(configured.split(","))


def trackers(query):
    enabled = os.getenv("STUDIO_JACKETT_TRACKERS", "").split(",")
    asked = query.split(",") if query else enabled
    return list(dict.fromkeys(t.strip() for t in asked if t.strip() in enabled
                              and re.fullmatch("[a-z0-9-]+", t.strip())))[:8]


async def torrents(name, query, category):
    route = f"/api/v2.0/indexers/{name}/results"
    raw = await request("jackett", route, params={"Query": query})
    rows = []
    for item in json.loads(raw)["Results"][:300]:
        allowed = {("audiobooks" if n == 3030 else {2: "movies", 5: "series", 7: "books"}.get(n//1000))
                   for n in item.get("Category", []) if type(n) is int} - {None}
        allowed &= allowed_categories()
        if not allowed or category != "all" and category not in allowed:
            continue
        url = str(item.get("Details") or "")
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            url = ""
        public = item.get("TrackerType", "").lower() == "public"
        magnet = item.get("MagnetUri") or ""
        magnet = magnet.partition("&")[0]
        if not public or not re.fullmatch(r"magnet:\?xt=urn:btih:(?:[a-f0-9]{40}|[a-z2-7]{32})", magnet, re.I):
            magnet = ""
        download = ""
        if public and (address := item.get("Link")):
            parsed = urlsplit(address)
            if (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.query
                    and not parsed.fragment and parsed.path.lower().endswith(".torrent")):
                download = address
        rows.append({"title": short(item.get("Title")), "url": url, "source": name, "private": not public,
                     "_torrent": download, "public_torrent": bool(download),
                     "size": int(item.get("Size") or 0), "seeds": int(item.get("Seeders") or 0),
                     "date": short(item.get("PublishDate"))[:10], "magnet": magnet})
    return rows, None


def remember(uid, rows):
    now = clock.NOW()
    for key in list(SEARCHES):
        if SEARCHES[key][0] <= now:
            del SEARCHES[key]
    while len(SEARCHES) >= 256:
        SEARCHES.popitem(last=False)
    code = secrets.token_hex(6)
    SEARCHES[uid, code] = now + 86400, rows
    return code


def recall(uid, code):
    expires, rows = SEARCHES.get((uid, code), (0, []))
    if expires <= clock.NOW():
        raise ValueError()
    return rows


async def lookup(uid, q, torrent):
    if q.search_id:
        rows = recall(uid, q.search_id)
        if rows and (("private" in rows[0] or "torrent" in rows[0]) != torrent):
            raise ValueError()
        code, missing, quota = q.search_id, [], None
    else:
        query = " ".join(re.findall(r"[\w-]+", q.query)[:20])
        if not query:
            raise ValueError()
        sources = trackers(q.trackers) if torrent else BOOKS
        if not sources:
            raise ValueError()
        tasks = [torrents(s, query, q.category) if torrent else books(s, query, q.book_format, uid) for s in sources]
        found = await asyncio.gather(*tasks, return_exceptions=True)
        missing, combined, quota = [], {}, None
        for service, result in zip(sources, found):
            if isinstance(result, BaseException):
                missing.append(service)
                continue
            items, left = result
            if left is not None:
                quota = left
            for item in items:
                identity = (item["title"].casefold(), str(item.get("authors", "")).casefold(), item.get("year"))
                previous = combined.get(identity)
                if (not previous or item.get("_file") and not previous.get("_file")
                        or item.get("seeds", 0) > previous.get("seeds", 0)):
                    combined[identity] = item
        rows = sorted(combined.values(), key=lambda i: -i.get("seeds", 0))[:q.limit]
        code = remember(uid, rows)
    return {"results": [{k: v for k, v in item.items() if not k.startswith("_")} for item in rows],
            "search_id": code, "unavailable": missing, "quota": quota}


async def torrent(uid, code, number):
    import web_page

    items = recall(uid, code)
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
    async with asyncio.timeout(30):
        raw, _, _ = await web_page._fetch(url, torrent=True)
    if not raw.startswith(b"d") or not raw.endswith(b"e") or b"4:infod" not in raw:
        raise ValueError()
    return None, raw


async def download(uid, code, number):
    rows = recall(uid, code)
    if not 1 <= number <= len(rows):
        raise ValueError()
    item = rows[number-1]
    source, key, fmt = item["source"], item.get("_file"), item.get("format")
    if not key or fmt not in FORMATS or not item["url"].startswith(origin(source)+"/"):
        raise ValueError()
    if source == "archive":
        meta = json.loads(await request(source, "/metadata/" + key))
        name = next((f["name"] for f in meta["files"] if f.get("name", "").lower().endswith("."+fmt)
                     and not f.get("private") and "/" not in f["name"]), None)
        if not name:
            raise ValueError()
        key = "/download/" + key + "/" + quote(name, safe="")
    elif source == "libgen":
        page = await request(source, "/ads.php", params={"md5": key})
        tree = html.document_fromstring(page, parser=html.HTMLParser(no_network=True, encoding="utf-8"))
        for href in tree.xpath(".//a/@href"):
            url = urlsplit(href)
            if (url.path.split("/")[-1] == "get.php" and parse_qs(url.query).get("md5", [""])[0].lower() == key):
                key = file_route(source, href)
                break
        else:
            raise ValueError()
    elif source == "zlib":
        cookie = zlib_user(uid)
        if not cookie or not re.fullmatch(r"/book/[0-9]+/[a-zA-Z0-9]+", key):
            raise ValueError()
        result = json.loads(await request(source, "/eapi" + key + "/file", cookie=cookie))
        if result.get("success") != 1:
            raise ValueError()
        key = file_route(source, result["file"]["downloadLink"])
    elif source != "flibusta":
        raise ValueError()
    raw = await request(source, key, limit=documents.DOC_MAX, download=True)
    if raw.startswith(b"PK") and fmt not in ("epub", "docx"):
        import office_tools
        entries = await asyncio.to_thread(office_tools.unpack, "book.zip", raw)
        if len(entries) != 1 or not entries[0][0].lower().endswith("."+fmt):
            raise ValueError()
        raw = entries[0][1]
    prefixes = {"epub": b"PK", "pdf": b"%PDF-", "djvu": b"AT&TFORM", "docx": b"PK",
                "doc": b"\xd0\xcf\x11\xe0", "rtf": b"{\\rtf"}
    if (not raw or not raw.startswith(prefixes.get(fmt, b"")) or b"<html" in raw[:500].lower()
            or fmt in ("mobi", "azw3") and raw[60:68] != b"BOOKMOBI"
            or fmt == "fb2" and b"FictionBook" not in raw[:2048]):
        raise ValueError()
    return fmt, raw
