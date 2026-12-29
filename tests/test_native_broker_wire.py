"""Бинарные пакеты и ограничения брокера медиаконтейнера, без сети."""
from urllib.parse import urlsplit

from studio_native import core


def test_worker_credential_requires_exactly_one_header(golden):
    for path in (b"/studio-asr/1/a", b"/other", b"/studio- x", b""):
        for auth in (b"", b"Authorization", b"Authorization: one\r\nauthorization: one",
                     b"other: yes\r\nAuthorization:\t abc:def\v "):
            golden(core.worker_credential, b"GET " + path + b" HTTP/1.1\r\n" + auth + b"\r\n\r\n")


def test_service_packet_filters_and_replaces_client_headers(golden):
    raw = [b"POST /studio-asr/0/speech/transcriptions?lang=ru HTTP/1.1", b"Host: invalid",
           b"Authorization: Bearer local", b"Content-Type: audio/wav", b"Content-Length: 42",
           b"Expect: 100-continue", b"", b""]
    pin = "sha256//" + "A" * 43 + "="
    service = {"asr": "https://asr.example.test:8443/v1/", "asr_key": "test-key", "asr_pin": pin}
    packet = golden(core.service_packet, raw, service)
    assert packet[:6] == ("asr.example.test", 8443, True, pin, 42, True)
    assert b"local" not in packet[-1] and packet[-1].endswith(b"content-length: 42\r\n\r\n")
    for patch in ({"asr_key": None}, {"asr_key": "bad value"}, {"asr_pin": pin + "x"},
                  {"asr": "http://asr.example.test"}, {"asr_pin": ""}):
        golden(core.service_packet, raw, service | patch)
    raw[0] = b"GET /studio-remote/1/v1/capabilities HTTP/1.0"
    golden(core.service_packet, raw, service | {"remote": "https://a.test http://b.test", "remote_key": "fixture"})


def test_forward_packet_and_dns_selection(golden):
    raw = [b"", b"Connection: keep-alive", b"Host: other", b"Accept: */*", b"", b""]
    for method, destination in (("GET", "http://example.test/"), ("GET", "http://example.test?a=b"),
                                ("POST", "https://example.test"), ("CONNECT", "example.test:443"),
                                ("CONNECT", "example.test:88"), ("CONNECT", "example.test:80/not-allowed"),
                                ("2", "http://example.test/")):
        for allowed in (None, {("example.test", 443)}, set()):
            golden(core.proxy_packet, method, destination, "HTTP/1.1", raw, allowed, {80, 443})
    records = [(0, 0, 0, "", (ip, 80)) for ip in ("192.0.2.1", "192.0.2.1", "::1")]
    for selected in ([], records, records[:2]):
        for public in (True, False):
            golden(core.broker_ips, selected, public, lambda ip: ip != "::1")


def test_proxy_negotiation_packets(golden):
    for auth in ("", "user:p%40ss@", ":%D1%8F@", "x%00x@", "x" * 256 + "@"):
        for ip in ("192.0.2.1", "2001:db8::1"):
            golden(core.proxy_connect, urlsplit(f"https://{auth}example.test"), ip, 443)
            for scheme in ("socks4a", "socks5", "socks5h"):
                golden(core.socks_packets, urlsplit(f"{scheme}://{auth}example.test"), ip, 443)
    for reply in ((5, 0, 0, 1), (5, 0, 0, 3), (5, 0, 0, 4), (5, 0, 0, 2), (5, 1, 0, 1)):
        golden(core.socks_reply, bytes(reply))
