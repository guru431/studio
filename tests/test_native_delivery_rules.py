import pytest

from studio_native import core


def test_notification_sessions_and_deduplication(golden):
    rows = [dict(server="url", topic="topic", lang=lang, digest=n) for n, lang in enumerate(["ru", "en", "ru"])]
    assert core.ntfy_targets(rows, {2}) == [rows[1]]
    assert core.delivery_languages(rows) == ['en', 'ru']
    assert core.ntfy_previous({"server": "old", "token_enc": b"x"}, "new") is None
    assert core.ntfy_previous(None, "url") is None
    for code in (200, 201, 302, 401, 403, 500):
        golden(core.ntfy_issue, code)
    golden(core.push_headers, 120, "auth")
    screens = {"expired": 10, "new": 11}
    core.notice_visible(screens, 20, 10, "session", True)
    assert screens == {"new": 11, "session": 20}
    core.notice_visible(screens, 21, 10, "session", False)
    assert not screens


def test_change_of_smtp_destination_never_reuses_password(golden):
    golden(core.smtp_environment, {"STUDIO_SMTP_CONNECT_IP": " 192.0.2.1 ", "EXTRA": "ignored"}, "ssl", 0)
    for value in (None, "print", "test\x7f", "line\n"):
        golden(core.smtp_control, value)
    old = dict(host="mail.example.org", port=25, username="user", tls="starttls", password="old")
    assert core.smtp_destination(old) == ('mail.example.org', 25, '', 'starttls')
    for update in ({"host": " MAIL.example.org "}, {"tls": "plain"}, {"connect_ip": "192.0.2.1"},
                   {"port": 2525}, {"port": 2525, "password": ""}):
        b = old | {"password": None} | update
        golden.check("smtp_apply", core.smtp_apply(b, old))
        golden.check("smtp_destination", b)


def test_only_configured_invitation_addresses_and_public_string_fields(golden):
    for configured in ("", "https://example.org"):
        links = golden(core.mail_invite_links, "token", configured, "https://a.example.org/", "https://b.example.org")
        golden(core.mail_invite_body, links)
    for data in (None, [], {}, {"k": 3}, {"k": "v"}):
        golden(core.mail_public_fields, data)
    row = dict(digest="session", created=0, active=1, device=None, mobile=1, browser=None, os=None, model=None,
               label="one", ip=None, push=0, ntfy=1)
    item = golden(core.session_cards, [row], "session", lambda s: "handle")[0]
    assert item["current"] and "digest" not in item
    assert core.profile_exa_key(" x ", 10) == 'x'
    for value in ("", "я", "ab"*6):
        with pytest.raises(ValueError):
            core.profile_exa_key(value, 10)
