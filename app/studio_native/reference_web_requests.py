"""Веб-вызовы, выдача инструментов и параметры каталога."""
import json
import stat

from .reference_catalogue_routes import catalogue_origin
from .reference_directory_data import archive_books, catalogue_expire
from .reference_lookup_requests import web_destination
from .reference_media_retry import broker_target
from .reference_reader import web_request
from .reference_content import web_asked, web_label


def web_arguments(arguments):
    try:
        args = json.loads(arguments)
    except (ValueError, RecursionError):
        return None
    return args if isinstance(args, dict) else None


def web_call_plan(name, arguments, kinds, known, names, specs, hosts, limits, not_offered, not_known):
    kind = names.get(name)
    if kind is None or (kinds is not None and kind not in kinds):
        return {"kind": "unknown", "error": not_offered}, None
    args, param = web_arguments(arguments), specs[kind][2]
    request = web_request(name, kind, param, args, limits[0] if kind == "search" else limits[1])
    if "error" in request:
        return request, None
    value = web_destination(kind, request[param], known, hosts)
    if value is None:
        return {"kind": kind, param: request[param], "error": not_known}, None
    return None, (kind, param, args, value)


def web_call_arguments(kind, arguments, specs, query_max, url_max):
    if kind not in specs:
        return {}
    return web_asked(web_arguments(arguments), specs[kind][2], query_max if kind == "search" else url_max)


def web_call_label(kind, args, specs, limit):
    if kind not in specs:
        return ""
    return web_label(args, specs[kind][2], kind == "youtube", limit)


def web_exa_headers(key):
    if key and all(" " <= c <= "~" for c in key):
        return {"x-api-key": key}


def web_page_target(url):
    parts, host, port = broker_target(url, None)
    if port != (443 if parts.scheme == "https" else 80):
        raise ValueError("port")
    return host, port


def web_page_headers(original, named):
    headers = {"Host": original.netloc.decode("ascii"), "Accept-Encoding": "identity"}
    extensions = {"sni_hostname": original.raw_host.decode("ascii")} if named else {}
    return headers, extensions


def catalogue_setting(source, books, env):
    if source not in (*books, "jackett"):
        raise ValueError()
    setting = "STUDIO_JACKETT_URL" if source == "jackett" else "STUDIO_BOOK_" + source.upper() + "_URL"
    return catalogue_origin(env.get(setting, "https://archive.org" if source == "archive" else ""))


def catalogue_search(source, query, fmt):
    if source == "libgen":
        return "/index.php", {"params": {"req": query, "res": 25}}
    if source == "flibusta":
        return "/opds/search", {"params": {"searchType": "books", "searchTerm": query}}
    if source == "zlib":
        return "/eapi/book/search", {"form": {"message": query, "limit": 25, "extensions[]": fmt}}
    return "/advancedsearch.php", {"params": archive_books(query)}


def catalogue_items(source, data):
    if source == "libgen":
        table, = data.xpath('//table[@id="tablelibgen"]')
        return table.xpath(".//tr")
    if source == "flibusta":
        if not data.tag.endswith("}feed"):
            raise ValueError()
        return data.findall("{*}entry")
    if source == "zlib":
        return data["books"]
    return data["response"]["docs"]


def catalogue_store(searches, uid, rows, now, code):
    catalogue_expire(searches, now)
    searches[uid, code] = now + 86400, rows
    return code


def approved_files(metadata, size):
    for index, info in enumerate(metadata):
        if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return False
        if index and not stat.S_ISREG(info.st_mode):
            return False
    return size <= 128 << 20
