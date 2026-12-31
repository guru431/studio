"""Read a public HTML or plain-text source without a provider key."""
import httpx
from lxml.etree import ParserError

from media_broker import addresses
from upstream import named
from studio_native import core, execute

TIMEOUT = 12
MAX_BYTES = 2 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
FEEDS = {"application/rss+xml", "application/atom+xml", "application/xml", "text/xml", "application/rdf+xml"}
IGNORED = ("script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "template")


async def _fetch(url: str, *, torrent=False, feed=False) -> tuple[bytes, str, str | None]:
    async with httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)) as client:
        return await execute(core.web_fetch(client, url, torrent, feed, (addresses, named)))


async def _receive(stream, url, torrent, feed):
    async with stream as reply:
        return await execute(core.web_receive_page(reply, url, torrent, feed))


def _extract(raw: bytes, kind: str, encoding: str | None) -> tuple[str, str]:
    if kind == "application/pdf":
        import documents
    else:
        documents = None
    return core.web_page_document(raw, kind, encoding, IGNORED, documents)


async def read(url: str) -> tuple[str, str]:
    return await execute(core.web_source(url, None, False))
