"""Opt-in catalogues. No user-supplied network destinations, tokens, or arbitrary download URLs."""
import asyncio
from collections import OrderedDict
import os
import secrets
from types import SimpleNamespace

import httpx

import clock
import documents
import reference_routes
import upstream
from studio_native import core

SEARCHES = OrderedDict()
BOOKS = ("archive", "flibusta", "libgen", "zlib")
CATALOG = SimpleNamespace(id="catalogue")
FORMATS = {"epub", "pdf", "djvu", "fb2", "mobi", "azw3", "doc", "docx", "txt", "rtf"}


def origin(source):
    return core.catalogue_setting(source, BOOKS, os.environ)


def zlib_user(uid):
    return core.catalogue_account(os.getenv("STUDIO_BOOK_ZLIB_ACCOUNTS", "{}"), uid)


def file_route(source, link):
    return core.catalogue_file_route(origin(source), link, os.getenv("STUDIO_BOOK_" + source.upper() + "_FILES", ""))


async def request(source, route, *, params=None, form=None, limit=4 << 20, cookie="", download=False, redirects=3):
    method, url, options = core.catalogue_connection(source, route, cookie, download, (form, params),
                                                       (os.environ, origin, file_route))
    async with reference_routes.stream(source, method, url, conn=CATALOG, **options) as res:
        if (next_url := core.catalogue_redirect(url, res, download, redirects)) is not None:
            return await request(source, next_url, download=True, limit=limit, redirects=redirects-1)
        res.raise_for_status()
        result = core.BoundedBody(limit)
        async for part in res.aiter_bytes():
            if not result.append(part):
                raise ValueError()
        return result.take()


async def books(source, query, fmt, uid):
    base, route, options = core.catalogue_book_request(source, query, fmt, uid, origin, zlib_user)
    raw = await request(source, route, **options)
    rows, user, profile = core.catalogue_book_rows(source, fmt, base, raw, options.get("cookie"))
    if profile:
        try:
            user = core.catalogue_profile(await request(source, "/eapi/user/profile", cookie=options["cookie"]))
        except (ValueError, KeyError, AttributeError, upstream.UpstreamRefused, httpx.HTTPError):
            user = {}
    return rows, core.catalogue_quota(user) if source == "zlib" else None


def allowed_categories():
    return core.catalogue_categories(os.getenv("STUDIO_TORRENT_CATEGORIES"))


async def torrents(name, query, category):
    route = f"/api/v2.0/indexers/{name}/results"
    raw = await request("jackett", route, params={"Query": query})
    return core.catalogue_torrent_rows(name, category, allowed_categories(), raw), None


def remember(uid, rows):
    return core.catalogue_store(SEARCHES, uid, rows, clock.NOW(), secrets.token_hex(6))


def recall(uid, code, torrent=None):
    return core.catalogue_recall(SEARCHES, uid, code, clock.NOW(), torrent)


async def lookup(uid, q, torrent):
    if q.search_id:
        rows = recall(uid, q.search_id, torrent)
        return core.catalogue_response(rows, q.search_id, [], None)
    query, sources = core.catalogue_targets(q, torrent, BOOKS, os.getenv("STUDIO_JACKETT_TRACKERS", ""))
    tasks = [torrents(s, query, q.category) if torrent else books(s, query, q.book_format, uid) for s in sources]
    found = await asyncio.gather(*tasks, return_exceptions=True)
    return core.catalogue_results(uid, sources, found, q.limit, remember)


async def torrent(uid, code, number):
    import web_page

    magnet, url = core.torrent_target(recall(uid, code), number)
    if magnet is not None:
        return magnet, None
    async with asyncio.timeout(30):
        raw, _, _ = await web_page._fetch(url, torrent=True)
    if not core.torrent_content(raw):
        raise ValueError()
    return None, raw


async def download(uid, code, number):
    source, key, fmt, lookup = core.catalogue_book_selection(uid, recall(uid, code), number, FORMATS, origin, zlib_user)
    if lookup is not None:
        path, options = lookup
        raw = await request(source, path, **options)
        key = core.catalogue_download_link(source, key, fmt, raw, file_route)
    raw = await request(source, key, limit=documents.DOC_MAX, download=True)
    if raw.startswith(b"PK") and fmt not in ("epub", "docx"):
        import office_tools
        entries = await asyncio.to_thread(office_tools.unpack, "book.zip", raw)
        raw = core.catalogue_unpacked(entries, fmt)
    if not core.book_content(fmt, raw):
        raise ValueError()
    return fmt, raw
