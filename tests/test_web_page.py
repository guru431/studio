import asyncio

import httpx
import pytest

import web_page
from public_address import public_ip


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


def test_ip_literal_uses_ip_certificate_verification_without_sni_override(monkeypatch):
    async def addresses(host, port, *, public):
        assert (host, port, public) == ("93.184.216.34", 443, True)
        return [host]

    def reply(request):
        assert request.headers["Host"] == "93.184.216.34"
        assert "sni_hostname" not in request.extensions
        return httpx.Response(200, headers={"Content-Type": "text/plain"}, stream=httpx.ByteStream(b"hello"))

    client = httpx.AsyncClient
    monkeypatch.setattr(web_page, "addresses", addresses)
    monkeypatch.setattr(web_page.httpx, "AsyncClient",
                        lambda **options: client(transport=httpx.MockTransport(reply), **options))
    assert asyncio.run(web_page.read("https://93.184.216.34/")) == ("", "hello")


def test_translation_prefix_is_not_a_public_destination():
    assert not public_ip("::ffff:0:10.0.0.1")
    assert public_ip("2606:4700:4700::1111")
