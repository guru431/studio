"""Opt-in catalogues. No user-supplied network destinations, tokens, or arbitrary download URLs."""
from collections import OrderedDict
import os
import secrets
from types import SimpleNamespace

import clock
import documents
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
    return await execute(core.catalogue_request(source, route, (form, params), cookie, download, redirects, limit))


async def books(source, query, fmt, uid):
    return await execute(core.catalogue_books_query(source, query, fmt, uid))


def allowed_categories():
    return core.catalogue_categories(os.getenv("STUDIO_TORRENT_CATEGORIES"))


async def torrents(name, query, category):
    return await execute(core.catalogue_tracker(name, query, category))


def remember(uid, rows):
    return core.catalogue_store(SEARCHES, uid, rows, clock.NOW(), secrets.token_hex(6))


def recall(uid, code, torrent=None):
    return core.catalogue_recall(SEARCHES, uid, code, clock.NOW(), torrent)


async def lookup(uid, q, torrent):
    enabled = os.getenv("STUDIO_JACKETT_TRACKERS", "")
    return await execute(core.catalogue_lookup_run(uid, q, torrent, enabled))


async def torrent(uid, code, number):
    return await execute(core.catalogue_download_torrent(recall(uid, code), number))


async def download(uid, code, number):
    return await execute(core.catalogue_download_run(uid, code, number))
