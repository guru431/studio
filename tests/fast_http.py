"""Buffer ordinary test HTTP responses on the application loop."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar

import httpx2
from starlette.testclient import TestClient


_REQUEST_STREAMING = ContextVar("studio_test_request_streaming", default=False)
_CLIENT = ("testclient", 50000)


def filter_http_routes(app, patch):
    """Skip unrelated include_router branches in fast tests. FastAPI still selects the route."""
    from fastapi.routing import APIRoute, APIRouter
    from starlette.routing import Match

    def literals(router, prefix):
        # Inspect the declarations without building FastAPI's dependencies for unused routes.
        for route in router.routes:
            if type(route) is APIRoute:
                yield (prefix + route.path).partition("{")[0]
            elif type(getattr(route, "original_router", None)) is APIRouter:
                yield from literals(route.original_router, prefix + route.include_context.prefix)
            else:
                yield ""  # Leave mixed branches (mounts, WebSockets, custom matchers) alone.

    for branch in app.routes:
        router = getattr(branch, "original_router", None)
        if type(router) is not APIRouter:
            continue
        prefixes = tuple(set(literals(router, branch.include_context.prefix)))
        if not prefixes or "" in prefixes:
            continue

        def matches(scope, original=branch.matches, prefixes=prefixes,
                    version=router._get_routes_version, initial=router._get_routes_version()):
            # Use FastAPI's own invalidation check, including changes to child routers.
            if (scope["type"] == "http" and not scope.get("root_path")
                    and not scope["path"].startswith(prefixes) and version() == initial):
                return Match.NONE, {}
            return original(scope)

        patch.setattr(branch, "matches", matches)


class _BufferedTransport(httpx2.BaseTransport):
    def __init__(self, client, streaming):
        self.client = client
        self.streaming = streaming
        self.buffered = httpx2.ASGITransport(self._app, client=_CLIENT)
        self.loop = None

    async def _app(self, scope, receive, send):
        scope["state"] = self.client.app_state.copy()
        await self.client.app(scope, receive, send)

    async def _response(self, request):
        response = await self.buffered.handle_async_request(request)
        body = b"".join([chunk async for chunk in response.aiter_raw()])
        return httpx2.Response(response.status_code, headers=response.headers.raw,
                               stream=httpx2.ByteStream(body), extensions=response.extensions)

    def handle_request(self, request):
        portal = self.client.portal
        if portal is None or _REQUEST_STREAMING.get() or request.url.scheme not in {"http", "https"}:
            return self.streaming.handle_request(request)
        request.read()
        if self.loop is not None:
            # The worker already owns this asyncio loop. Submit the coroutine directly
            # instead of waiting for the portal to start a task and then for its result.
            return asyncio.run_coroutine_threadsafe(self._response(request), self.loop).result()
        return portal.call(self._response, request)

    def close(self):
        self.streaming.close()


class FastTestClient(TestClient):
    """Keep redirects, cookies, lifespan, streaming and WebSockets with TestClient."""

    def __init__(self, app, *, base_url, backend_options):
        super().__init__(app, base_url=base_url, backend_options=backend_options, client=_CLIENT)
        # TestClient has no transport argument. Its HTTPX client still owns the
        # request and response, including cookie extraction and redirect handling.
        self._transport = _BufferedTransport(self, self._transport)

    @asynccontextmanager
    async def _lifespan(self):
        # The portal outlives the test. Only its own tasks can survive shutdown.
        original = asyncio.all_tasks()
        try:
            async with self.app.router.lifespan_context(self.app) as state:
                if state:
                    self.app_state.update(state)
                self._transport.loop = asyncio.get_running_loop()
                yield
        finally:
            self._transport.loop = None
            pending = asyncio.all_tasks() - original
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

    @contextmanager
    def on_portal(self, portal):
        self.portal = portal
        try:
            with portal.wrap_async_context_manager(self._lifespan()):
                yield self
        finally:
            self.portal = None
            self.close()

    def send(self, request, *, stream=False, **kwargs):
        token = _REQUEST_STREAMING.set(stream)
        try:
            return super().send(request, stream=stream, **kwargs)
        finally:
            _REQUEST_STREAMING.reset(token)
