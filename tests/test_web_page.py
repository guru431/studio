import asyncio

import httpx
import pytest

import web_page


def test_direct_reader_pins_addresses_and_rechecks_redirects(monkeypatch):
    requests = []
    checked = []
    url = "https://public.example.test/article"

    def reply(request):
        requests.append(request)
        if request.url.path == "/article":
            return httpx.Response(302, headers={"Location": "https://second.example.test/story"})
        return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"},
                              stream=httpx.ByteStream("<title>Статья</title><nav>Меню</nav><main><p>Факты</p></main>".encode()))

    async def addresses(host, port, *, public):
        assert public and port == 443
        checked.append(host)
        return ["93.184.216.34"]

    client = httpx.AsyncClient
    monkeypatch.setattr(web_page, "addresses", addresses)
    monkeypatch.setattr(web_page.httpx, "AsyncClient",
                        lambda **options: client(transport=httpx.MockTransport(reply), **options))
    assert asyncio.run(web_page.read(url)) == ("Статья", "Факты")
    assert checked == ["public.example.test", "second.example.test"]
    assert [r.url.host for r in requests] == ["93.184.216.34"] * 2
    assert [r.headers["Host"] for r in requests] == checked
    assert [r.extensions["sni_hostname"] for r in requests] == checked

    async def deny_second(host, port, *, public):
        if host == "second.example.test":
            raise ValueError("address")
        return await addresses(host, port, public=public)

    requests.clear()
    monkeypatch.setattr(web_page, "addresses", deny_second)
    with pytest.raises(ValueError, match="страница недоступна"):
        asyncio.run(web_page.read(url))
    assert len(requests) == 1
