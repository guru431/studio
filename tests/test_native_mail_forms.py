"""Сравнение почтовых форм с эталоном без подключения к SMTP."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args)
    return result


def test_email_normalization_and_component_limits():
    assert same("email_address", "\x1cK+Box@A-1.Example.COM\t") == "k+box@a-1.example.com"
    longest = "x" * 64 + "@" + ("d" * 63 + ".") * 2 + "a" * 61
    assert same("email_address", longest) == longest
    for bad in [longest + "a", "ı@example.org", "ſ@example.org", ".x@a.co", "x.@a.co", "x..y@a.co",
                "x@a..co", "x@a.-b.co", "x@a-.co", "x@a.c1", "x@a.b", "x@a@b.co", "x@a.co\nmore",
                "x" * 65 + "@a.co", "x@" + "a" * 64 + ".com", "x@a." + "a" * 64]:
        assert same("email_address", bad) is None


def test_smtp_normalization_validation_and_public_fields():
    fields = dict(host=" smtp.example.com\t", connect_ip=" 2001:0db8::1 ", sender=" Studio <s@example.org> ",
                  username="Имя", tls="ssl", port=465)
    config = same("smtp_fields", fields)
    assert config["connect_ip"] == "2001:db8::1" and config["host"] == "smtp.example.com"
    assert fields["sender"].startswith(" ")
    for change in [dict(host="bad/name"), dict(sender="s"), dict(connect_ip="invalid"),
                   dict(username="name\x7f"), dict(host="bad\nname"), dict(sender="x@y.com, a@b.com")]:
        with pytest.raises(ValueError) as expected:
            reference.smtp_fields(fields | change)
        with pytest.raises(ValueError) as caught:
            core.smtp_fields(fields | change)
        assert str(expected.value) == str(caught.value)
    public = same("smtp_public", dict(config, reenter=1, password="unused"), True, {"last": None})
    assert "password" not in public and public["password_set"] is True and public["reenter"] is True
    for tls, port in [("plain", -1), ("ssl", 65536), ("starttls", 0), ("unknown", 10 ** 30), ("ssl", 65535)]:
        same("smtp_port", tls, port)


def test_invitation_status_precedence_and_visible_fields():
    row = dict(id="id", email="mail@example.com", comment="Текст", is_admin=1, created=0, expires=10,
               user_id=None, accepted=None, revoked=None, sent=1, token_hash="unused")
    rows = [dict(row, accepted=0, user_id=1), dict(row, accepted=0), dict(row, revoked=0, sent=0),
            dict(row, sent=0), row, dict(row, expires=11)]
    items = same("mail_invitations", rows, lambda: 10)
    assert [r["status"] for r in items] == ["accepted", "deleted", "revoked", "failed", "expired", "pending"]
    assert all("token_hash" not in r and r["is_admin"] is True for r in items)
    assert same("mail_invitation", row, lambda: 9) == dict(items[4], status="pending")


def test_login_notice_both_languages_and_unknown_device():
    for details in [("phone", "Browser", "OS"), ("computer", "", None), (None, None, ""), ("other", "Б", "ОС")]:
        same("mail_login_notice", "2026-01-01 12:00 UTC", *details, "192.0.2.1")
