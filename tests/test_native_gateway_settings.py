import httpx
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")
PORTS = {"http": 80, "https": 443}


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_gateway_origin_and_request_fields_preserve_caller_headers():
    def allowed():
        return ["example.test:443", "127.0.0.1:80"]

    base = httpx.URL("https://example.test/a")
    assert same("gateway_addresses", [(0, 0, 0, "", (ip, 443)) for ip in ("a", "a", "b")]) == ["a", "b"]
    for address in ("https://example.test:443/b", "http://example.test", "https://пример.test:8443/path",
                    "https://[::1]:8080", "http://127.0.0.1", "https://example.test:80000/x"):
        url = httpx.URL(address)
        same("gateway_allowed", url, PORTS, allowed)
        same("gateway_same_origin", base, url, PORTS)
        source = {"headers": {"X": "1"}, "extensions": {"test": 2}, "follow_redirects": True}
        named, result = same("gateway_options", url, source, PORTS)
        assert not result["follow_redirects"] and source["follow_redirects"]
        assert ("Host" in result["headers"]) == named
        assert source["headers"] == {"X": "1"} and source["extensions"] == {"test": 2}
    assert not same("gateway_allowed", None, PORTS, None)
    assert not same("gateway_same_origin", base, None, PORTS)


def test_ldap_settings_no_reuse_across_targets_or_on_decryption_failure():
    for encoded in ("", "IHB1YmxpYyA=", "/w==", "%%%"):
        same("ldap_environment", "url", "base", "group", "dn", encoded)
    old = {"url": "ldaps://example.test", "bind_dn": "dn", "ca_pem": "example"}
    assert same("ldap_reuse", old, old, False)
    assert not same("ldap_reuse", old, old, True)
    for key in old:
        assert not same("ldap_reuse", old | {key: "changed"}, old, False)
    assert same("ldap_location_found", {"result": 0}, [{"type": "searchResEntry"}])
    assert not same("ldap_location_found", {"result": 0}, [])


def test_profile_text_and_removal():
    same("profile_text", "a😀")
    for value in ("bad\x00", "\udfff"):
        for api in (core, reference):
            with pytest.raises(ValueError, match="недопустимые знаки"):
                api.profile_text(value)
    blank = dict(system_text=" ", params={}, suggestions=[], model_params={})
    assert same("profile_write", 1, blank, None)[0].startswith("DELETE")
    same("profile_write", 1, dict(blank, system_text="Привет"), lambda: 123)
