"""Сверка порядка входных проверок и сохранения второго фактора."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from studio_native import core


def test_reject_csrf_before_mail_or_session_data():
    request = SimpleNamespace(method="POST", headers={}, state=SimpleNamespace())
    live = SimpleNamespace(id=1), "csrf", True, False
    result = core.session_admit(request, live, ("cookie", "csrf", (), ()),
                                  (lambda a, b: a == b, pytest.fail, pytest.fail, pytest.fail),
                                  lambda data, status_code: (data["detail"]["code"], status_code))
    assert result[:2] == (403, ("csrf", 403)) and not vars(request.state)


def test_passkey_attempt_is_reserved_before_verification():
    events = []
    accounts = SimpleNamespace(reserve_code_attempt=events.append, delete_token=events.append)
    row = dict(digest="digest", user_id=1)

    def verify(*args):
        events.append("verify")

    assert not core.authenticator_passkey(None, {"credential": "[]"}, "token", row, accounts, verify)
    assert not events
    assert core.authenticator_passkey(None, {"credential": "{}"}, "token", row, accounts, verify)
    assert events == ["digest", "verify", "token"]


def test_empty_password_is_free_and_locked_bucket_skips_reservation():
    hooks = lambda _: True, pytest.fail, pytest.fail, pytest.fail
    assert core.session_password_start(None, 1, "", "key", 5, "dummy", hooks) == (422, None)
    assert core.session_password_start(None, 1, "password", "key", 5, "dummy", hooks) == (429, None)


def test_confirmation_rechecks_the_same_session_and_refunds_only_its_reservation():
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE users(id, disabled, ldap_guid, pw_hash);
            CREATE TABLE sessions(user_id, digest, expires);
            CREATE TABLE auth_attempts(id INTEGER PRIMARY KEY, bucket, actor, created);
            INSERT INTO users VALUES(1,0,NULL,'current');
            INSERT INTO sessions VALUES(1,'session',10),(1,'other',99);
            INSERT INTO auth_attempts(bucket) VALUES('earlier');
        """)
        hooks = (lambda _: False, lambda _: 0, repr, lambda: 5)
        errors = SimpleNamespace(warning=pytest.fail), HTTPException
        attempt = core.PasswordConfirmation(db, 1, "test", ("session", "action"), (5, "dummy"), hooks, errors)
        assert db.execute("SELECT COUNT(*) FROM auth_attempts").fetchone()[0] == 2
        with pytest.raises(HTTPException) as exc:
            attempt.finish(db, True, "", (lambda uid, stored: stored == "current", lambda: 10, repr), errors)
        assert exc.value.status_code == 401
        assert [row[0] for row in db.execute("SELECT bucket FROM auth_attempts")] == ["earlier"]


def test_session_gate_never_publishes_user_before_email_and_lock_checks(golden):
    def run(module, confirmed, locked, path):
        state = SimpleNamespace()
        request = SimpleNamespace(method="GET", headers={}, cookies={"sid": "sample"},
                                  url=SimpleNamespace(path=path), state=state)
        user = SimpleNamespace(id=1)
        live = user, "csrf", True, True
        settings = "sid", "csrf", {"/email"}, {"/lock"}
        checks = pytest.fail, str.upper, lambda _: confirmed, lambda *args: locked
        status, response, _, digest, renewed = module.session_admit(request, live, settings, checks, dict)
        if status == 200:
            assert state.user is user and state.csrf == "csrf" and state.digest == "SAMPLE" and state.locked
        else:
            assert not vars(state) and response["headers"]["Cache-Control"] == "no-store"
        return status, response, digest, renewed

    for confirmed, locked, path, status in (
        (False, True, "/me", 428), (True, True, "/me", 423),
        (True, False, "/me", 200), (False, True, "/lock", 200),
    ):
        args = confirmed, locked, path
        result = run(core, *args)
        golden.check("session", result)
        assert result[0] == status


def test_registration_requires_challenge_and_verification():
    with pytest.raises(ValueError):
        core.passkey_verify_registration({}, None, "example.test", "https://example.test", pytest.fail)
    request = core.passkey_verify_registration({}, b"example", "example.test", "https://example.test", dict)
    assert request == dict(credential={}, expected_challenge=b"example", expected_rp_id="example.test",
                           expected_origin="https://example.test", require_user_verification=True)
