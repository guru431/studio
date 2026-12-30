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
from studio_native import core, execute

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
        redirect = core.catalogue_response_route(url, res, download, redirects, limit)
        if redirect is not None:
            target, follow = redirect
            return await request(source, target, **follow)
        result = await execute(core.read_limited(res.aiter_bytes(), limit))
        if result is None:
            raise ValueError()
        return result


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
    enabled = os.getenv("STUDIO_JACKETT_TRACKERS", "")
    return await execute(core.catalogue_lookup_run(uid, q, torrent, enabled))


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
    return await execute(core.catalogue_download_run(uid, code, number))
