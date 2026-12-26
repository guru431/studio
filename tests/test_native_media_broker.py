"""Границы обмена между веб-сервером и изолированным обработчиком."""
from urllib.parse import urlsplit

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def rejected(name, *args):
    with pytest.raises(ValueError) as expected:
        getattr(reference, name)(*args)
    with pytest.raises(ValueError) as result:
        getattr(core, name)(*args)
    assert result.value.args == expected.value.args


def test_download_addresses_and_proxy_redaction():
    for value in ("https://example.org:8080/", "http://пример.рф:80/#описание", "https://[::1]:443"):
        same("download_url", value)
    for value in ("ftp://a", "http://a:70000", "", "http://a\\b", "http://a/\x1c", "http://u@h", "http://"):
        rejected("download_url", value)
    for value in ("https://user:sample@example.org:8080", "socks5h://user:sample@[::1]:1080", "http://example.org"):
        same("download_proxy", value)
        assert "sample" not in same("proxy_address", value)
    for value in ("http://host:0", "ftp://host", "http://host/x", "http://ho%st", "http://host:70000", ""):
        rejected("download_proxy", value)
        assert same("proxy_address", value) is None


def test_only_youtube_cookie_records_are_saved():
    rows = ["# Netscape HTTP Cookie File", "#HttpOnly_.YOUTUBE.COM\tTRUE\t/\tTRUE\t0\tname\tпример",
            "m.youtube.com\tFALSE\t/sub\tTRUE\t123\tname\t", "youtube.com.example.org\tTRUE\t/\tTRUE\t1\ta\tb",
            "www.youtube.com\tTRUE\t/\tTRUE\t١\ta\tb", "youtube.com\tTRUE\t/\tTRUE\t0\ta\tb\0"]
    data = "\r\n".join(rows).encode("utf-8-sig")
    assert same("download_cookies", data).splitlines() == rows[:3]
    assert same("download_cookies", data + b"\n\xff") is None


def test_broker_service_allow_list():
    services = {"remote": "https://a.example.org\t https://b.example.org", "asr": "https://c.example.org"}
    for url in ("/studio-asr/0/speech/transcriptions", "/studio-remote/1/v1/capabilities",
                "/studio-remote/00/v1/jobs/a-B1/outputs/z?offset=2"):
        same("service_route", "POST", urlsplit(url), "HTTP/1.1", services)
    for url in ("/studio-asr/1/speech/limits", "/studio-remote/2/v1/uploads", "/studio-remote/0/jobs",
                "/studio-remote/0/v1/jobs/../result", "/studio-remote/0/v1/jobs#x",
                "https://example.org/studio-asr/0/speech/limits"):
        rejected("service_route", "GET", urlsplit(url), "HTTP/1.0", services)


def test_service_and_proxy_header_contracts():
    line = b"POST /studio-asr/0/speech/transcriptions HTTP/1.1"
    raw = [line, b"Host: example.org", b"Proxy-Authorization: example", b"X-Note: \xff",
           b"cONTEnt-tYPe: \tx/test  ", b"Content-Length: 0042", b"Expect: 100-Continue", b"", b""]
    assert same("broker_request", raw) == tuple(line.decode().split())
    assert same("service_headers", raw) == (b"content-type: x/test\r\ncontent-length: 0042\r\n", 42, True)
    assert same("proxy_headers", raw) == b"\r\n".join(raw[3:])
    assert same("proxy_headers", [line, b"", b""]) == b"\r\n"
    for extra in (b"host: repeated", b"Transfer-Encoding: chunked", b"Content-type: duplicate"):
        rejected("service_headers", raw[:-2] + [extra, b"", b""])
    for value in (b"-1", b"+4", b"2148532225", b"", b"00000000001"):
        rejected("service_headers", [line, b"Content-Length: " + value, b"", b""])
    for value in (b"host", b" bad: name", b":", b"host:\n", b"name: v\x00", b"name: v\r"):
        rejected("broker_request", [line, value, b"", b""])
