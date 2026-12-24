"""Server-configured routes for the explicit read-only reference tools."""
from contextlib import AsyncExitStack, asynccontextmanager
import os
from urllib.parse import urlsplit

import httpx

import state
import upstream


def proxy_url():
    value = os.getenv("STUDIO_SERVICES_PROXY", "")
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or parts.path not in ("", "/") or not upstream.is_allowed(value)):
        raise ValueError("unavailable service proxy")
    return value


@asynccontextmanager
async def stream(service, method, url, *, conn=None, auth=None, **kw):
    """Retry connection setup only. Never replay a partial response, authorization refusal or policy denial."""
    mode = os.getenv("STUDIO_ROUTE_" + service.upper(), "direct")
    if mode not in ("direct", "proxy", "fallback"):
        raise ValueError("service route")
    if conn is not None:
        url, kw = await upstream._prepare(conn, url, kw, keyless=auth is None, auth=auth)
    else:
        kw["follow_redirects"] = False
    async with AsyncExitStack() as stack:
        if mode != "proxy":
            try:
                response = await stack.enter_async_context(state.HTTP.stream(method, url, **kw))
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if mode != "fallback":
                    raise
            else:
                yield response
                return
        client = await stack.enter_async_context(httpx.AsyncClient(proxy=proxy_url(), trust_env=False))
        async with client.stream(method, url, **kw) as response:
            yield response
