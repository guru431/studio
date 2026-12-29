from random import Random
from types import SimpleNamespace

from studio_native import core


def test_login_form_percent_decoding_and_first_nonblank(golden):
    for data in (b"", b"login=+&login=x&password=%20%20a%25", b"login=%1cname%1d&next=&next=chat",
                 b"login=%ff%ff&password=%f0%9f%80%ff", "login=Ёлка&password=%2B+%D0%B0".encode(),
                 b"password=x=y&login=foo%2&ignored&next=x;y", b"log%69n=test&pass%77ord=%00"):
        golden(core.login_fields, data)
    rng = Random(87)
    for _ in range(150):
        raw = bytes(rng.choices(b"adef6789+=&% \0\xd0\x80\xef\xff", k=40))
        golden(core.login_fields, b"login=" + raw + b"&password=" + raw)
    golden(core.login_html, '{{login}} {{next}}', '🪶<&>"' * 70, "cleaner")


def test_cleaner_grant_rejects_repeated_fields_and_invalid_bytes(golden):
    first = b"grant_type=authorization_code&redirect_uri=https%3A%2F%2Fexample.test"
    payload = first + b"&code=" + b"a"*43 + b"&code_verifier=" + b"~"*64
    for extra in (b"", b"&x=%ff", b"&extra=\xf0", b"&code=other", b"&code=", b"&client_id=client",
                  b"&a=1&b=2&c=3&d=4", b"&e="*5, b"&", b"&x", b"&redirect_uri=", b"&x=%qq"):
        golden(core.oidc_form, payload + extra, "client", "https://example.test")
    assert core.oidc_form(b"", "client", "https://example.test") == ('unsupported_grant_type', None, None)
    assert core.oidc_ticket_body(b'{"token":"p-' + b"a"*43 + b'"}', "p-") == 'p-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    golden(core.oidc_issue_code, "key", "session", "client", SimpleNamespace(challenge="abc", nonce="def"), 15, 5)
    golden(core.oidc_redeem, "key", "binding", 10)
    for renew in (True, False):
        for expires in (12, 24):
            _, args = golden(core.oidc_token_write, "key", "session", "client", {"expires": expires}, 10, 5, renew)
            assert args[-1] == min(expires, 15)


def test_session_renewal_and_deletion_queries(golden):
    golden(core.session_create, 1, "key", "csrf", 10, 5, "phone")
    for session in (None, (1, "csrf", False), (1, "csrf", True)):
        golden(core.session_change, session, "key", 10, 5)
    for keep in (None, "key"):
        golden(core.session_drop, 1, keep)


def test_job_and_device_notifications_match(golden):
    notices = {"scans": ("ocr", "ready", "failed"), "images": ("photo", "ready", "failed")}
    for table in notices:
        golden(core.job_notice_query, table, "sample", 10, notices)
        for state in ("done", "failed"):
            result = golden(core.job_notice, dict(user_id=1, state=state), table, "sample", "", False, notices, set)
            assert result[1] == ("ready" if table == "images" and state == "done" else "failed")
    golden(core.unread_scans_query, ["a", "b"])
    assert core.reminder_intervals([("a", 0), ("b", 30)]) == {'a': 0, 'b': 1800}
    golden(core.push_subscription, 3, "session", "url", ("p", "q"), 10, "en")
    for test in (False, True):
        golden(core.ntfy_recipients, 3, 10, test, "session")
    for token in (None, "", "new"):
        body = SimpleNamespace(token=token, topic="test", enabled=True, lang=None)
        for server in ("new", "old"):
            _, args = golden(core.ntfy_write, 3, "key", server, body, dict(server="old", token_enc=b"old"),
                           token.encode() if token else None, lambda _: "ru")
            assert args[-2] == (b"old" if server == "old" and token is None else token.encode() if token else None)
