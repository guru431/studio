"""Server-configured routes for the explicit read-only reference tools."""
from contextlib import AsyncExitStack, asynccontextmanager
import os

import httpx

import state
from studio_native import core
import upstream


def proxy_url():
    return core.reference_proxy(os.getenv("STUDIO_SERVICES_PROXY", ""), upstream.is_allowed)


@asynccontextmanager
async def stream(service, method, url, *, conn=None, auth=None, **kw):
    """Retry connection setup only. Never replay a partial response, authorization refusal or policy denial."""
    direct, retry = core.reference_route(service, os.environ, kw, conn is not None)
    if conn is not None:
        url, kw = await upstream._prepare(conn, url, kw, keyless=auth is None, auth=auth)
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
