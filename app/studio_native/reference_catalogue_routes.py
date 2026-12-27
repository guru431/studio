"""Отбор результатов каталога и разрешённых адресов загрузки."""
import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from .reference_catalogues import catalogue_public


def catalogue_origin(value):
    host = value.rstrip("/")
    parts = urlsplit(host)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise ValueError()
    return host


def catalogue_account(raw, uid):
    try:
        account = json.loads(raw)[str(uid)]
        user, key = account["userid"], account["key"]
        if re.fullmatch("[0-9]{1,24}", user) and re.fullmatch("[0-9a-zA-Z_-]{8,256}", key):
            return f"remix_userid={user}; remix_userkey={key}"
    except (ValueError, KeyError, TypeError):
        pass
    return ""


def catalogue_file_route(base, link, configured):
    path = unquote(urlsplit(link).path)
    if ".." in path.split("/") or "\\" in path:
        raise ValueError()
    parts = urlsplit(urljoin(base + "/", link))
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.fragment
            or ".." in parts.path.split("/") or "\\" in link):
        raise ValueError()
    permitted = {urlsplit(base).netloc}
    permitted.update(s.strip().lower() for s in configured.split(","))
    if parts.netloc.lower() not in permitted:
        raise ValueError()
    return parts.geturl()


def catalogue_headers(source, route, cookie, download, api_key):
    headers = {}
    if source == "jackett":
        headers["X-Api-Key"] = api_key
    if cookie and source == "zlib" and route.startswith("/eapi/") and not download:
        headers["Cookie"] = cookie
    return headers


def catalogue_recall(searches, uid, code, now, torrent=None):
    expires, rows = searches.get((uid, code), (0, []))
    if expires <= now or (torrent is not None and rows and (("private" in rows[0] or "torrent" in rows[0]) != torrent)):
        raise ValueError()
    return rows


def catalogue_response(rows, code, missing, quota):
    return {"results": catalogue_public(rows), "search_id": code, "unavailable": missing, "quota": quota}


def catalogue_selection(rows, number, formats, origin):
    if not 1 <= number <= len(rows):
        raise ValueError()
    item = rows[number-1]
    source, key, fmt = item["source"], item.get("_file"), item.get("format")
    if not key or fmt not in formats or not item["url"].startswith(origin(source)+"/"):
        raise ValueError()
    if source == "zlib" and not re.fullmatch(r"/book/[0-9]+/[a-zA-Z0-9]+", key):
        raise ValueError()
    return source, key, fmt


def catalogue_unpacked(entries, fmt):
    if len(entries) != 1 or not entries[0][0].lower().endswith("."+fmt):
        raise ValueError()
    return entries[0][1]
