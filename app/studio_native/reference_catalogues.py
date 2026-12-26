"""Эталон для каталожного поиска."""
import re
from urllib.parse import urlsplit


def short(value):
    if isinstance(value, list):
        return ", ".join(map(str, value[:4]))[:300]
    return " ".join(str(value or "").split())[:300]


def catalogue_books(source, fmt, base, items, signed_in):
    rows = []

    def add(title, author, year, lang, size, path, file=""):
        rows.append({"title": short(title), "authors": [short(author)], "year": short(year)[:4],
                     "language": short(lang), "format": fmt, "size": short(size), "source": source,
                     "url": base + path, "available": bool(file), "_file": file})

    if source == "libgen":
        for row in items[:100]:
            cells = row.xpath("./td")
            if len(cells) >= 9 and cells[7].text_content().strip().lower() == fmt:
                book = re.search("md5=([a-fA-F0-9]{32})", " ".join(cells[8].xpath(".//a/@href")))
                if book:
                    add(*(cells[i].text_content() for i in (0, 1, 3, 4, 6)), "/ads.php?md5=" + book[1], book[1].lower())
    elif source == "flibusta":
        for item in items[:100]:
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
        for item in items[:25]:
            path = f"/book/{item['id']}/{item['hash']}"
            if item.get("extension", "").lower() == fmt and re.fullmatch(r"/book/[0-9]+/[a-zA-Z0-9]+", path):
                add(item["title"], item.get("author"), item.get("year"), item.get("language"),
                    item.get("filesizeString") or item.get("filesize"), path, path if signed_in else "")
    else:
        for item in items[:75]:
            key = item["identifier"]
            if (not re.fullmatch(r"[\w-][\w.-]*", key) or str(item.get("access-restricted-item")).lower() == "true"
                    or fmt not in str(item.get("format", "")).lower()):
                continue
            add(item["title"], item.get("creator"), item.get("year") or item.get("date"), item.get("language"),
                item.get("item_size"), "/details/" + key, key)
    return rows


def catalogue_trackers(query, configured):
    enabled = configured.split(",")
    asked = query.split(",") if query else enabled
    return list(dict.fromkeys(t.strip() for t in asked if t.strip() in enabled
                              and re.fullmatch("[a-z0-9-]+", t.strip())))[:8]


def catalogue_torrents(name, category, kinds, results):
    rows = []
    for item in results[:300]:
        allowed = {("audiobooks" if n == 3030 else {2: "movies", 5: "series", 7: "books"}.get(n//1000))
                   for n in item.get("Category", []) if type(n) is int} - {None}
        allowed &= kinds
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
    return rows


def catalogue_query(text):
    return " ".join(re.findall(r"[\w-]+", text)[:20])


def catalogue_merge(sources, found, limit):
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
    rows = sorted(combined.values(), key=lambda i: -i.get("seeds", 0))[:limit]
    return rows, missing, quota


def catalogue_public(rows):
    return [{k: v for k, v in item.items() if not k.startswith("_")} for item in rows]


def book_content(fmt, raw):
    prefixes = {"epub": b"PK", "pdf": b"%PDF-", "djvu": b"AT&TFORM", "docx": b"PK",
                "doc": b"\xd0\xcf\x11\xe0", "rtf": b"{\\rtf"}
    return not (not raw or not raw.startswith(prefixes.get(fmt, b"")) or b"<html" in raw[:500].lower()
            or fmt in ("mobi", "azw3") and raw[60:68] != b"BOOKMOBI"
            or fmt == "fb2" and b"FictionBook" not in raw[:2048])
