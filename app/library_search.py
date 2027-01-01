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


origin = core.catalogue_book_origin
zlib_user = core.catalogue_user_cookie
file_route = core.catalogue_download_route


async def request(source, route, *, params=None, form=None, limit=4 << 20, cookie="", download=False, redirects=3):
    return await execute(core.catalogue_request(source, route, (form, params), cookie, download, redirects, limit))


async def books(source, query, fmt, uid):
    return await execute(core.catalogue_books_query(source, query, fmt, uid))


allowed_categories = core.catalogue_allowed_categories


async def torrents(name, query, category):
    return await execute(core.catalogue_tracker(name, query, category))


remember = core.catalogue_remember
recall = core.catalogue_recall_rows


async def lookup(uid, q, torrent):
    enabled = os.getenv("STUDIO_JACKETT_TRACKERS", "")
    return await execute(core.catalogue_lookup_run(uid, q, torrent, enabled))


async def torrent(uid, code, number):
    return await execute(core.catalogue_download_torrent(recall(uid, code), number))


async def download(uid, code, number):
    return await execute(core.catalogue_download_run(uid, code, number))
