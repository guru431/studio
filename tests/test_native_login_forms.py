from random import Random
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_login_form_percent_decoding_and_first_nonblank():
    for data in (b"", b"login=+&login=x&password=%20%20a%25", b"login=%1cname%1d&next=&next=chat",
                 b"login=%ff%ff&password=%f0%9f%80%ff", "login=Ёлка&password=%2B+%D0%B0".encode(),
                 b"password=x=y&login=foo%2&ignored&next=x;y", b"log%69n=test&pass%77ord=%00"):
        same("login_fields", data)
    rng = Random(87)
    for _ in range(150):
        raw = bytes(rng.choices(b"adef6789+=&% \0\xd0\x80\xef\xff", k=40))
        same("login_fields", b"login=" + raw + b"&password=" + raw)
    same("login_html", '{{login}} {{next}}', '🪶<&>"' * 70, "cleaner")


def test_cleaner_grant_rejects_repeated_fields_and_invalid_bytes():
    first = b"grant_type=authorization_code&redirect_uri=https%3A%2F%2Fexample.test"
    payload = first + b"&code=" + b"a"*43 + b"&code_verifier=" + b"~"*64
    for extra in (b"", b"&x=%ff", b"&extra=\xf0", b"&code=other", b"&code=", b"&client_id=client",
                  b"&a=1&b=2&c=3&d=4", b"&e="*5, b"&", b"&x", b"&redirect_uri=", b"&x=%qq"):
        same("oidc_form", payload + extra, "client", "https://example.test")
    same("oidc_form", b"", "client", "https://example.test")
    same("oidc_ticket_body", b'{"token":"p-' + b"a"*43 + b'"}', "p-")
    same("oidc_issue_code", "key", "session", "client", SimpleNamespace(challenge="abc", nonce="def"), 15, 5)
    same("oidc_redeem", "key", "binding", 10)
    for renew in (True, False):
        for expires in (12, 24):
            _, args = same("oidc_token_write", "key", "session", "client", {"expires": expires}, 10, 5, renew)
            assert args[-1] == min(expires, 15)


def test_session_renewal_and_deletion_queries():
    same("session_create", 1, "key", "csrf", 10, 5, "phone")
    for session in (None, (1, "csrf", False), (1, "csrf", True)):
        same("session_change", session, "key", 10, 5)
    for keep in (None, "key"):
        same("session_drop", 1, keep)


def test_job_and_device_notifications_match():
    notices = {"scans": ("ocr", "ready", "failed"), "images": ("photo", "ready", "failed")}
    for table in notices:
        same("job_notice_query", table, "sample", 10, notices)
        for state in ("done", "failed"):
            result = same("job_notice", dict(user_id=1, state=state), table, "sample", "", False, notices, set)
            assert result[1] == ("ready" if table == "images" and state == "done" else "failed")
    same("unread_scans_query", ["a", "b"])
    same("reminder_intervals", [("a", 0), ("b", 30)])
    same("push_subscription", 3, "session", "url", ("p", "q"), 10, "en")
    for test in (False, True):
        same("ntfy_recipients", 3, 10, test, "session")
    for token in (None, "", "new"):
        body = SimpleNamespace(token=token, topic="test", enabled=True, lang=None)
        for server in ("new", "old"):
            _, args = same("ntfy_write", 3, "key", server, body, dict(server="old", token_enc=b"old"),
                           token.encode() if token else None, lambda _: "ru")
            assert args[-2] == (b"old" if server == "old" and token is None else token.encode() if token else None)
