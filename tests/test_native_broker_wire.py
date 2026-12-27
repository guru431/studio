"""Бинарные пакеты и ограничения брокера медиаконтейнера, без сети."""
from urllib.parse import urlsplit

import pytest

from studio_native import core, reference


def same(name, *args):
    try:
        expected = getattr(reference, name)(*args)
    except ValueError as exc:
        with pytest.raises(ValueError) as error:
            getattr(core, name)(*args)
        assert error.value.args == exc.args
    else:
        actual = getattr(core, name)(*args)
        assert actual == expected
        if isinstance(expected, bytes):
            assert isinstance(actual, bytes)
        if isinstance(expected, tuple):
            assert [type(x) for x in actual] == [type(x) for x in expected]
        return actual


def test_worker_credential_requires_exactly_one_header():
    for path in (b"/studio-asr/1/a", b"/other", b"/studio- x", b""):
        for auth in (b"", b"Authorization", b"Authorization: one\r\nauthorization: one",
                     b"other: yes\r\nAuthorization:\t abc:def\v "):
            same("worker_credential", b"GET " + path + b" HTTP/1.1\r\n" + auth + b"\r\n\r\n")


def test_service_packet_filters_and_replaces_client_headers():
    raw = [b"POST /studio-asr/0/speech/transcriptions?lang=ru HTTP/1.1", b"Host: invalid",
           b"Authorization: Bearer local", b"Content-Type: audio/wav", b"Content-Length: 42",
           b"Expect: 100-continue", b"", b""]
    pin = "sha256//" + "A" * 43 + "="
    service = {"asr": "https://asr.example.test:8443/v1/", "asr_key": "test-key", "asr_pin": pin}
    packet = same("service_packet", raw, service)
    assert packet[:6] == ("asr.example.test", 8443, True, pin, 42, True)
    assert b"local" not in packet[-1] and packet[-1].endswith(b"content-length: 42\r\n\r\n")
    for patch in ({"asr_key": None}, {"asr_key": "bad value"}, {"asr_pin": pin + "x"},
                  {"asr": "http://asr.example.test"}, {"asr_pin": ""}):
        same("service_packet", raw, service | patch)
    raw[0] = b"GET /studio-remote/1/v1/capabilities HTTP/1.0"
    same("service_packet", raw, service | {"remote": "https://a.test http://b.test", "remote_key": "fixture"})


def test_forward_packet_and_dns_selection():
    raw = [b"", b"Connection: keep-alive", b"Host: other", b"Accept: */*", b"", b""]
    for method, destination in (("GET", "http://example.test/"), ("GET", "http://example.test?a=b"),
                                ("POST", "https://example.test"), ("CONNECT", "example.test:443"),
                                ("CONNECT", "example.test:88"), ("CONNECT", "example.test:80/not-allowed"),
                                ("2", "http://example.test/")):
        for allowed in (None, {("example.test", 443)}, set()):
            same("proxy_packet", method, destination, "HTTP/1.1", raw, allowed, {80, 443})
    records = [(0, 0, 0, "", (ip, 80)) for ip in ("192.0.2.1", "192.0.2.1", "::1")]
    for selected in ([], records, records[:2]):
        for public in (True, False):
            same("broker_ips", selected, public, lambda ip: ip != "::1")


def test_proxy_negotiation_packets():
    for auth in ("", "user:p%40ss@", ":%D1%8F@", "x%00x@", "x" * 256 + "@"):
        for ip in ("192.0.2.1", "2001:db8::1"):
            same("proxy_connect", urlsplit(f"https://{auth}example.test"), ip, 443)
            for scheme in ("socks4a", "socks5", "socks5h"):
                same("socks_packets", urlsplit(f"{scheme}://{auth}example.test"), ip, 443)
    for reply in ((5, 0, 0, 1), (5, 0, 0, 3), (5, 0, 0, 4), (5, 0, 0, 2), (5, 1, 0, 1)):
        same("socks_reply", bytes(reply))
