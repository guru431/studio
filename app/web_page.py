"""Read a public HTML or plain-text source without a provider key."""
import asyncio

import httpx
from lxml.etree import ParserError

from media_broker import addresses
from upstream import named
from studio_native import core

TIMEOUT = 12
MAX_BYTES = 2 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
FEEDS = {"application/rss+xml", "application/atom+xml", "application/xml", "text/xml", "application/rdf+xml"}
IGNORED = ("script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "template")


async def _fetch(url: str, *, torrent=False, feed=False) -> tuple[bytes, str, str | None]:
    async with httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)) as client:
        for _ in range(5):
            host, port = core.web_page_target(url)
            ips = await addresses(host, port, public=True)
            original = httpx.URL(url)
            # Connect to the checked address, but use the original host for TLS verification and HTTP.
            headers, extensions = core.web_page_headers(original, named(original))
            for ip in ips:
                try:
                    async with client.stream("GET", original.copy_with(host=ip), headers=headers,
                                             extensions=extensions) as reply:
                        kind = reply.headers.get("content-type", "").split(";")[0].strip().lower()
                        if feed and reply.status_code == 200 and kind in FEEDS:
                            if reply.headers.get("content-encoding", "identity").lower() != "identity":
                                raise ValueError("encoding")
                            redirect = None
                        else:
                            redirect, kind = core.web_page_response(url, reply, REDIRECTS, torrent)
                        if redirect is not None:
                            url = redirect
                            break
                        data = core.BoundedBody(MAX_BYTES)
                        async for chunk in reply.aiter_raw():
                            if not data.append(chunk):
                                raise ValueError("size")
                        return data.take(), kind, reply.charset_encoding
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    continue
            else:
                raise ValueError("connection")
    raise ValueError("redirects")


def _extract(raw: bytes, kind: str, encoding: str | None) -> tuple[str, str]:
    if kind == "application/pdf":
        import documents
    else:
        documents = None
    return core.web_page_document(raw, kind, encoding, IGNORED, documents)


async def read(url: str) -> tuple[str, str]:
    try:
        async with asyncio.timeout(TIMEOUT):
            raw, kind, encoding = await _fetch(url)
        return await asyncio.to_thread(_extract, raw, kind, encoding)
    except (TimeoutError, ValueError, LookupError, OSError, ParserError, httpx.HTTPError):
        raise ValueError("страница недоступна для чтения") from None
