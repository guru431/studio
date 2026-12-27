import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_notification_sessions_and_deduplication():
    rows = [dict(server="url", topic="topic", lang=lang, digest=n) for n, lang in enumerate(["ru", "en", "ru"])]
    assert same("ntfy_targets", rows, {2}) == [rows[1]]
    same("delivery_languages", rows)
    same("ntfy_previous", {"server": "old", "token_enc": b"x"}, "new")
    same("ntfy_previous", None, "url")
    for code in (200, 201, 302, 401, 403, 500):
        same("ntfy_issue", code)
    same("push_headers", 120, "auth")
    for lib in (core, reference):
        screens = {"expired": 10, "new": 11}
        lib.notice_visible(screens, 20, 10, "session", True)
        assert screens == {"new": 11, "session": 20}
        lib.notice_visible(screens, 21, 10, "session", False)
        assert not screens


def test_change_of_smtp_destination_never_reuses_password():
    same("smtp_environment", {"STUDIO_SMTP_CONNECT_IP": " 192.0.2.1 ", "EXTRA": "ignored"}, "ssl", 0)
    for value in (None, "print", "test\x7f", "line\n"):
        same("smtp_control", value)
    old = dict(host="mail.example.org", port=25, username="user", tls="starttls", password="old")
    same("smtp_destination", old)
    for update in ({"host": " MAIL.example.org "}, {"tls": "plain"}, {"connect_ip": "192.0.2.1"},
                   {"port": 2525}, {"port": 2525, "password": ""}):
        a = old | {"password": None} | update
        b = a.copy()
        assert reference.smtp_apply(a, old) == core.smtp_apply(b, old)
        assert a == b


def test_only_configured_invitation_addresses_and_public_string_fields():
    for configured in ("", "https://example.org"):
        links = same("mail_invite_links", "token", configured, "https://a.example.org/", "https://b.example.org")
        same("mail_invite_body", links)
    for data in (None, [], {}, {"k": 3}, {"k": "v"}):
        same("mail_public_fields", data)
    row = dict(digest="session", created=0, active=1, device=None, mobile=1, browser=None, os=None, model=None,
               label="one", ip=None, push=0, ntfy=1)
    item = same("session_cards", [row], "session", lambda s: "handle")[0]
    assert item["current"] and "digest" not in item
    same("profile_exa_key", " x ", 10)
    for value in ("", "я", "ab"*6):
        for lib in (core, reference):
            with pytest.raises(ValueError):
                lib.profile_exa_key(value, 10)
