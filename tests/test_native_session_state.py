from dataclasses import make_dataclass

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_renewal_expiry_and_lock_share_the_same_time():
    user = make_dataclass("User", ["id", "login", "name", "admin", "theme", "connection", "model"])
    row = dict(id=1, login="name", name="Имя", is_admin=1, theme="dark", default_connection_id=None,
               default_model="id", csrf="test", disabled=0, expires=201., renewed=50., screen_lock=1, seen=20.,
               screen_lock_timeout=50)
    for now in (100., 100.1, 200., 201.):
        same("session_view", row, now, True, 50, 30, user)
    same("session_view", row | {"disabled": 1}, 100., True, 0, 0, user)
    same("screen_state", dict(pin=1, pin_fails=11), row, ["chat"], False, True, "test", 10)
    same("login_buckets", "me", "loop", "loop")
    same("login_buckets", "me", "remote", "loop")
    same("admin_changed_fields", {"pw_hash": "hidden", "password_reset": 0, "name": "User"})
    for n in (0, 4, 5, 6, 8, 1024, 1025):
        same("password_length", n, 8, 1024)
        same("login_delay", n, 5, 30)


def test_one_use_expiry_and_session_cleanup():
    a, b = {}, {}
    key = ("one", "login", "origin")
    other = ("two", "login", "origin")
    for record, impl in ((a, core), (b, reference)):
        impl.challenge_issue(record, key, b"a", 50., 10.)
        impl.challenge_issue(record, other, b"b", 60., 10.)
        assert impl.challenge_take(record, key, 60., 10.) == b"a"
        assert impl.challenge_take(record, key, 60., 10.) is None
        impl.challenge_issue(record, key, b"c", 70.5, 10.)
        assert other not in record
        impl.challenges_forget(record, {"two"})
        assert record[key] == (b"c", 70.5)
        impl.challenges_forget(record, {"one"})
    assert a == b == {}


def test_public_headers_and_frame_source_are_route_specific():
    for path in ("/", "/share", "/f/x", "/fake", "/account/page", "/static/a.js", "/static/v/x/page"):
        results = []
        for impl in (core, reference):
            headers = {"content-type": "text/html; charset=utf-8"}
            impl.response_headers(headers, path, {"Referrer-Policy": "no-referrer"}, {"X-A": "account"},
                                  "script-src 'self'", lambda: "https://example.org", (False, 200, "x", "immutable"))
            results.append(headers)
        assert results[0] == results[1]
