from dataclasses import make_dataclass

from studio_native import core


def test_renewal_expiry_and_lock_share_the_same_time(golden):
    user = make_dataclass("User", ["id", "login", "name", "admin", "theme", "connection", "model"])
    row = dict(id=1, login="name", name="Имя", is_admin=1, theme="dark", default_connection_id=None,
               default_model="id", csrf="test", disabled=0, expires=201., renewed=50., screen_lock=1, seen=20.,
               screen_lock_timeout=50)
    for now in (100., 100.1, 200., 201.):
        golden(core.session_view, row, now, True, 50, 30, user)
    assert core.session_view(row | {"disabled": 1}, 100., True, 0, 0, user) is None
    golden(core.screen_state, dict(pin=1, pin_fails=11), row, ["chat"], False, True, "test", 10)
    assert core.login_buckets("me", "loop", "loop") == [('pair', 'me', 'loop')]
    assert core.login_buckets("me", "remote", "loop") == [('pair', 'me', 'remote'), ('ip', 'remote')]
    assert core.admin_changed_fields({"pw_hash": "hidden", "password_reset": 0, "name": "User"}) == 'name, password'
    for n in (0, 4, 5, 6, 8, 1024, 1025):
        golden(core.password_length, n, 8, 1024)
        golden(core.login_delay, n, 5, 30)


def test_one_use_expiry_and_session_cleanup():
    record = {}
    key = ("one", "login", "origin")
    other = ("two", "login", "origin")
    core.challenge_issue(record, key, b"a", 50., 10.)
    core.challenge_issue(record, other, b"b", 60., 10.)
    assert core.challenge_take(record, key, 60., 10.) == b"a"
    assert core.challenge_take(record, key, 60., 10.) is None
    core.challenge_issue(record, key, b"c", 70.5, 10.)
    assert other not in record
    core.challenges_forget(record, {"two"})
    assert record[key] == (b"c", 70.5)
    core.challenges_forget(record, {"one"})
    assert record == {}


def test_public_headers_and_frame_source_are_route_specific(golden):
    for path in ("/", "/share", "/f/x", "/fake", "/account/page", "/static/a.js", "/static/v/x/page"):
        headers = {"content-type": "text/html; charset=utf-8"}
        core.response_headers(headers, path, {"Referrer-Policy": "no-referrer"}, {"X-A": "account"},
                              "script-src 'self'", lambda: "https://example.org", (False, 200, "x", "immutable"))
        golden.check("headers", headers)
