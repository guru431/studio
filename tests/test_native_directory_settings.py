"""Поля LDAP и ответы HTTPS без обращения к каталогу и службе Apache."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args)
    return result


def test_ldap_form_and_public_projection():
    fields = dict(enabled=True, url=" ldaps://DC.example.org/\t", base="\x1cDC=example ", group=" CN=Группа\u2003",
                  bind_dn="\nCN=Reader", ca_pem="\nfirst\nsecond\n")
    config = same("ldap_fields", fields)
    assert config["base"] == "DC=example" and config["ca_pem"] == "first\nsecond"
    assert fields["url"].startswith(" ")
    assert same("ldap_public", dict(config, extra=True), True, False) == dict(config, password_set=True, reenter=False)
    assert same("ldap_public", {}, True, True) == dict(url="", base="", group="", bind_dn="", ca_pem="",
                                                       enabled=False, password_set=False, reenter=True)


def test_ldap_transport_and_directory_names():
    names = ("DC=example", "CN=Группа", "CN=Reader")
    for address, expected in [
        ("LDAPS://DC.example.org/", ("dc.example.org", 636, True)),
        ("ldap://[2001:db8::1]", ("2001:db8::1", 389, False)),
        ("ldaps://dc.example.org:65535", ("dc.example.org", 65535, True)),
    ]:
        assert same("ldap_endpoint", address, *names) == expected

    bad = [(url, *names) for url in [
        "https://dc", "ldap://", "ldap://@dc", "ldap://dc:0", "ldap://dc:65536", "ldap://dc:bad",
        "ldap://dc/path", "ldap://dc?x", "ldap://dc#x", "ldap://d\tc", "ldap://d\u2003c", "ldap://dc%",
        "ldap://d\\c", "ldap://d\x00c",
    ]]
    for index, value in enumerate([" ", "CN=x\n", "a\x7fb"]):
        bad.append(("ldap://dc", *names[:index], value, *names[index + 1:]))
    for args in bad:
        with pytest.raises(ValueError) as expected:
            reference.ldap_endpoint(*args)
        with pytest.raises(ValueError) as caught:
            core.ldap_endpoint(*args)
        assert caught.value.args == expected.value.args


def test_https_status_overrides_port_and_errors_keep_fallbacks():
    for suffix, port in [("", 443), (":0", 443), (":8443", 8443)]:
        assert same("https_public", "https://example.org" + suffix, {}) == {"port": port}
    status = {"port": 4443, "origin": "https://new.example.org:4443"}
    assert same("https_public", "https://example.org", status) == status
    messages = {"busy": "busy", "apply": "failed", "unavailable": "offline", "key": "key"}
    for error, code in [("busy", 409), ("apply", 503), ("unavailable", 503), ("key", 422), ("other", 422), (None, 422)]:
        assert same("https_error", error, messages) == (code, {"code": "https", "message": messages.get(error, "offline")})
