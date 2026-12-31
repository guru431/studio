"""Server-configured routes for the explicit read-only reference tools."""
from contextlib import AsyncExitStack, asynccontextmanager
import os

import httpx

from studio_native import core, execute
import upstream


def proxy_url():
    return core.reference_proxy(os.getenv("STUDIO_SERVICES_PROXY", ""), upstream.is_allowed)


@asynccontextmanager
async def stream(service, method, url, *, conn=None, auth=None, **kw):
    """Retry connection setup only. Never replay a partial response, authorization refusal or policy denial."""
    async with AsyncExitStack() as stack:
        yield await execute(core.reference_open(stack, service, method, url, conn, auth, kw))
