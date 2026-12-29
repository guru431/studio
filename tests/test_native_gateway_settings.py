import httpx
import pytest

from studio_native import core

PORTS = {"http": 80, "https": 443}


def test_gateway_origin_and_request_fields_preserve_caller_headers(golden):
    def allowed():
        return ["example.test:443", "127.0.0.1:80"]

    base = httpx.URL("https://example.test/a")
    assert core.gateway_addresses([(0, 0, 0, "", (ip, 443)) for ip in ("a", "a", "b")]) == ["a", "b"]
    for address in ("https://example.test:443/b", "http://example.test", "https://пример.test:8443/path",
                    "https://[::1]:8080", "http://127.0.0.1", "https://example.test:80000/x"):
        url = httpx.URL(address)
        golden(core.gateway_allowed, url, PORTS, allowed)
        golden(core.gateway_same_origin, base, url, PORTS)
        source = {"headers": {"X": "1"}, "extensions": {"test": 2}, "follow_redirects": True}
        named, result = golden(core.gateway_options, url, source, PORTS)
        assert not result["follow_redirects"] and source["follow_redirects"]
        assert ("Host" in result["headers"]) == named
        assert source["headers"] == {"X": "1"} and source["extensions"] == {"test": 2}
    assert not golden(core.gateway_allowed, None, PORTS, None)
    assert not golden(core.gateway_same_origin, base, None, PORTS)


def test_ldap_settings_no_reuse_across_targets_or_on_decryption_failure(golden):
    for encoded in ("", "IHB1YmxpYyA=", "/w==", "%%%"):
        golden(core.ldap_environment, "url", "base", "group", "dn", encoded)
    old = {"url": "ldaps://example.test", "bind_dn": "dn", "ca_pem": "example"}
    assert golden(core.ldap_reuse, old, old, False)
    assert not golden(core.ldap_reuse, old, old, True)
    for key in old:
        assert not golden(core.ldap_reuse, old | {key: "changed"}, old, False)
    assert golden(core.ldap_location_found, {"result": 0}, [{"type": "searchResEntry"}])
    assert not golden(core.ldap_location_found, {"result": 0}, [])


def test_profile_text_and_removal(golden):
    assert core.profile_text("a😀") == 'a😀'
    for value in ("bad\x00", "\udfff"):
        with pytest.raises(ValueError, match="недопустимые знаки"):
            core.profile_text(value)
    blank = dict(system_text=" ", params={}, suggestions=[], model_params={})
    assert golden(core.profile_write, 1, blank, None)[0].startswith("DELETE")
    golden(core.profile_write, 1, dict(blank, system_text="Привет"), lambda: 123)
