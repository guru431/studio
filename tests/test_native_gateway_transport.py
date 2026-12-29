"""Выбор транспорта без сети. Сверяем границы проверок до чтения ключа и передачи данных."""
import ipaddress

import httpx
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_public_ip_uses_global_classification_and_excludes_translation():
    for value in ("invalid", "0.0.0.0", "127.0.0.1", "224.1.1.1", "192.0.2.1",
                  "2001:db8::1", "ff00::1", "64:ff9b::808:808", "64:ff9b:1:ff00::1",
                  "::ffff:0:808:808", "::ffff:8.8.8.8", "2001:4860:4860::8888", "8.8.8.8"):
        assert core.gateway_public_ip(value, ipaddress.ip_address) == reference.gateway_public_ip(
            value, ipaddress.ip_address)
    for module in reference, core:
        assert not module.gateway_public_ip("64:ff9b::808:808", ipaddress.ip_address)


def test_refused_http_request_never_reads_token():
    def deny(*args):
        raise PermissionError

    for module in reference, core:
        for hooks in ((deny, pytest.fail, pytest.fail), (lambda *a: None, deny, pytest.fail)):
            with pytest.raises(PermissionError):
                module.gateway_http_plan(None, "https://example.test", {}, False, None, {}, hooks)


def test_address_pin_checks_full_answer_and_preserves_original_authority():
    for module in reference, core:
        conn = SimpleNamespace(id=1)
        url = httpx.URL("https://example.test:9443/path")
        name, port = module.gateway_resolve_target(url, {"https": 443})
        assert (name, port) == ("example.test", 9443)
        with pytest.raises(PermissionError):
            module.gateway_pin_url(conn, url, ["8.8.8.8", "127.0.0.1"], lambda value: value == "8.8.8.8",
                                   PermissionError)
        pinned = module.gateway_pin_url(conn, url, ["8.8.8.8"], bool, pytest.fail)
        assert url.host == "example.test" and pinned.host == "8.8.8.8" and pinned.port == 9443


def test_http_options_never_mutate_caller_or_follow_redirects():
    for module in reference, core:
        opts = {"headers": {"Accept": "application/json"}, "follow_redirects": True}
        hooks = lambda *a: None, lambda conn, url: httpx.URL(url), pytest.fail
        parsed, pin, fields = module.gateway_http_plan(None, "https://example.test", opts, False,
                                                      "Bearer sample", {"https": 443}, hooks)
        assert pin and parsed.host == "example.test" and not fields["follow_redirects"]
        assert fields["headers"]["Authorization"] == "Bearer sample"
        assert fields["headers"]["Host"] == fields["extensions"]["sni_hostname"] == "example.test"
        assert opts == {"headers": {"Accept": "application/json"}, "follow_redirects": True}
