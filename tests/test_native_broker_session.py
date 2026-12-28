"""Допуск управляемых медиаканалов и кэш последней проверенной версии."""
import hmac
from urllib.parse import urlsplit

import pytest

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_broker_admission_keeps_control_reserve_and_releases_both_scopes():
    for backend in (core, reference):
        clients = set(range(48))
        tunnels = dict.fromkeys(clients, "other")
        policy = lambda _: (None, "", {})
        for key in ("A", "P", "C", "next"):
            assert backend.broker_client(clients, key)
        assert not backend.broker_client(clients, "extra")
        assert backend.broker_open(b"Aid", lambda _: True, policy, "A", tunnels) == ("id", b"1", None)
        assert backend.broker_open(b"Pid", None, policy, "P", tunnels)[1].startswith(b"HTTP/1.1 503")
        assert backend.broker_open(b"Cid", None, policy, "C", tunnels)[1] == b"{}"
        backend.broker_finish(clients, tunnels, 4)
        assert 4 not in clients and 4 not in tunnels
        assert backend.broker_open(b"Pid", None, policy, "next", tunnels) == ("id", None, ("P", None, "", {}))
        assert tunnels["next"] == "id"
        backend.broker_finish(clients, tunnels, "next")
        assert list(backend.BrokerBody(0)) == []
        assert list(backend.BrokerBody(131073)) == [65536, 65536, 1]


def test_broker_headers_are_classified_before_delivery_and_credentials_checked():
    public = b"GET http://example.test/a?b=c HTTP/1.1\r\nHost: example.test\r\n\r\n"
    internal = b"GET /studio-asr/0/speech/limits HTTP/1.1\r\nAuthorization: Bearer fixture\r\n\r\n"
    assert same("broker_outbound", public, "job", "fixture", hmac.compare_digest) == b"Pjob" + public
    assert same("broker_outbound", internal, "job", "other", hmac.compare_digest) is None
    assert same("broker_outbound", internal, "job", "fixture", hmac.compare_digest) == b"Sjob" + internal
    assert same("broker_forward", internal, "S", set(), {80, 443}) == internal.split(b"\r\n")
    assert same("broker_forward", public, "P", None, {80, 443})[:2] == ("example.test", 80)
    for scheme in ("socks4", "socks5", "socks5h"):
        same("broker_socks", urlsplit(scheme + "://example.test"), "192.0.2.5", 443)
    for action in ("save", "remove", "read"):
        sql, args = same("media_cookie_query", 17, action, b"sealed")
        assert sql.count("?") == len(args) and args[0] == "youtube_cookies:17"
    with pytest.raises(ValueError):
        core.broker_forward(public, "P", set(), {80, 443})


def test_downloader_refresh_respects_ttl_and_does_not_cache_a_failed_verification_as_approved():
    for backend in (core, reference):
        cached = backend.ApprovedTool()
        calls = []

        def verify(folder):
            calls.append(folder)
            if len(calls) == 2:
                raise ValueError()
            return "checked"

        for now, refresh, result in ((1, False, "checked"), (10, False, "checked"), (10, True, "default"),
                                     (11, False, "default"), (20, False, "checked")):
            assert cached.select("default", refresh, now, 10, verify, "folder") == result
        assert calls == ["folder"] * 3
