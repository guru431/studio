"""Read a public HTML or plain-text source without a provider key."""
import asyncio
import re
from urllib.parse import urljoin

import httpx
from lxml import html
from lxml.etree import ParserError

from media_broker import addresses, target
from upstream import named

TIMEOUT = 12
MAX_BYTES = 2 * 1024 * 1024
REDIRECTS = {301, 302, 303, 307, 308}
IGNORED = ("script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "template")


async def _fetch(url: str, *, torrent=False) -> tuple[bytes, str, str | None]:
    async with httpx.AsyncClient(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)) as client:
        for _ in range(5):
            parts, host, port = target(url, None)
            if port != (443 if parts.scheme == "https" else 80):
                raise ValueError("port")
            ips = await addresses(host, port, public=True)
            original = httpx.URL(url)
            # Connect to the checked address, but use the original host for TLS verification and HTTP.
            headers = {"Host": original.netloc.decode("ascii"), "Accept-Encoding": "identity"}
            extensions = {"sni_hostname": original.raw_host.decode("ascii")} if named(original) else {}
            for ip in ips:
                try:
                    async with client.stream("GET", original.copy_with(host=ip), headers=headers,
                                             extensions=extensions) as reply:
                        if reply.status_code in REDIRECTS and (location := reply.headers.get("location")):
                            url = urljoin(url, location).split("#", 1)[0]
                            break
                        reply.raise_for_status()
                        kind = reply.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        allowed = ({"application/x-bittorrent", "application/octet-stream"} if torrent else
                                   {"text/html", "application/xhtml+xml", "text/plain", "application/pdf"})
                        if kind not in allowed:
                            raise ValueError("content type")
                        if reply.headers.get("content-encoding", "identity").lower() != "identity":
                            raise ValueError("encoding")
                        data = bytearray()
                        async for chunk in reply.aiter_raw():
                            if len(data) + len(chunk) > MAX_BYTES:
                                raise ValueError("size")
                            data.extend(chunk)
                        return bytes(data), kind, reply.charset_encoding
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    continue
            else:
                raise ValueError("connection")
    raise ValueError("redirects")


def _extract(raw: bytes, kind: str, encoding: str | None) -> tuple[str, str]:
    if kind == "application/pdf":
        import documents
        try:
            return "", documents.extract("source.pdf", raw)
        except documents.DocumentError:
            raise ValueError("pdf") from None
    if kind == "text/plain":
        return "", raw.decode(encoding or "utf-8", errors="replace")
    tree = html.document_fromstring(raw, parser=html.HTMLParser(encoding=encoding, no_network=True))
    title = " ".join(tree.xpath("string(//title)").split())[:300]
    for node in tree.iter(*IGNORED):
        node.drop_tree()
    body = next(iter(tree.xpath("//main | //article | //*[@role='main']")), None)
    if body is None:
        body = next(iter(tree.xpath("//body")), tree)
    for table in reversed(body.xpath(".//table")):
        rows = []
        for row in table.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
            cells = [" ".join(cell.text_content().split()).replace("|", r"\|") for cell in row.xpath("./th|./td")]
            if cells:
                rows.append(cells)
        if rows:
            width = max(map(len, rows))
            if width * len(rows) > 100_000:
                raise ValueError("table")
            rows.insert(1, ["---"] * width)
            table.clear(keep_tail=True)
            table.text = "\n" + "\n".join("| " + " | ".join(r + [""] * (width-len(r))) + " |" for r in rows) + "\n"
    for node in body.iter("p", "div", "li", "tr", "h1", "h2", "h3", "br"):
        node.tail = "\n" + (node.tail or "")
    text = "\n".join(line.strip() for line in re.sub(r"[^\S\n]+", " ", body.text_content()).splitlines() if line.strip())
    return title, text


async def read(url: str) -> tuple[str, str]:
    try:
        async with asyncio.timeout(TIMEOUT):
            raw, kind, encoding = await _fetch(url)
        title, text = await asyncio.to_thread(_extract, raw, kind, encoding)
        if not text.strip():
            raise ValueError("empty")
        return title, text
    except (TimeoutError, ValueError, LookupError, OSError, ParserError, httpx.HTTPError):
        raise ValueError("страница недоступна для чтения") from None
