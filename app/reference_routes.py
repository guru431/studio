"""Server-configured routes for the explicit read-only reference tools."""
from contextlib import AsyncExitStack, asynccontextmanager
import os
from urllib.parse import urlsplit

import httpx

import state
from studio_native import core
import upstream


def proxy_url():
    value = os.getenv("STUDIO_SERVICES_PROXY", "")
    parts = urlsplit(value)
    if not core.service_proxy(parts) or not upstream.is_allowed(value):
        raise ValueError("unavailable service proxy")
    return value


@asynccontextmanager
async def stream(service, method, url, *, conn=None, auth=None, **kw):
    """Retry connection setup only. Never replay a partial response, authorization refusal or policy denial."""
    mode = os.getenv("STUDIO_ROUTE_" + service.upper(), "direct")
    direct, retry = core.lookup_route(mode)
    if conn is not None:
        url, kw = await upstream._prepare(conn, url, kw, keyless=auth is None, auth=auth)
    else:
        kw["follow_redirects"] = False
    async with AsyncExitStack() as stack:
        if direct:
            try:
                response = await stack.enter_async_context(state.HTTP.stream(method, url, **kw))
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if not retry:
                    raise
            else:
                yield response
                return
        client = await stack.enter_async_context(httpx.AsyncClient(proxy=proxy_url(), trust_env=False))
        async with client.stream(method, url, **kw) as response:
            yield response
