"""Buffer ordinary test HTTP responses on the application loop."""

from contextvars import ContextVar

import httpx2
from starlette.testclient import TestClient


_REQUEST_STREAMING = ContextVar("studio_test_request_streaming", default=False)
_CLIENT = ("testclient", 50000)


class _BufferedTransport(httpx2.BaseTransport):
    def __init__(self, client, streaming):
        self.client = client
        self.streaming = streaming
        self.buffered = httpx2.ASGITransport(self._app, client=_CLIENT)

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

    def send(self, request, *, stream=False, **kwargs):
        token = _REQUEST_STREAMING.set(stream)
        try:
            return super().send(request, stream=stream, **kwargs)
        finally:
            _REQUEST_STREAMING.reset(token)
