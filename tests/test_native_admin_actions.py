"""Отказы панели до записи изменений и повторная проверка прав."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from studio_native import core


def test_smtp_change_requires_current_session_and_admin_before_comparison():
    calls = []

    def current():
        calls.append("read")
        return {"host": "updated.example.test"}

    checks = lambda _: calls.append("session"), lambda _: calls.append("admin")
    with pytest.raises(HTTPException) as exc:
        core.admin_check_settings(object(), {"host": "old.example.test"}, checks, current, "SMTP", HTTPException)
    assert calls == ["session", "admin", "read"]
    assert exc.value.status_code == 409 and exc.value.detail["code"] == "smtp_changed"


def test_allowlist_conflict_and_invalid_entry_do_not_publish():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE settings(key PRIMARY KEY, value)")
        first = "a.example.test:443"
        body = SimpleNamespace(entries=[first], expected_entries=["old"], comments={first: "Проверка"})

        def parse(value):
            if value == "bad":
                raise ValueError
            return value

        upstream = SimpleNamespace(parse_entry=parse, allowlist=lambda: [])
        assert core.admin_update_addresses(conn, body, upstream, None) is None
        body.expected_entries = []
        body.entries.append("bad")
        with pytest.raises(ValueError):
            core.admin_update_addresses(conn, body, upstream, None)
        assert not conn.execute("SELECT * FROM settings").fetchall()
        body.entries.pop()
        assert core.admin_update_addresses(conn, body, upstream, None) == {
            "entries": [first], "comments": body.comments}


def test_directory_reactivation_requires_fresh_check():
    actor = SimpleNamespace(id=1)
    body = SimpleNamespace(disabled=False, is_admin=None, login=None, name=None, password=None)
    user = dict(disabled=True, ldap=True)
    args = user, actor, body, "", pytest.fail, pytest.fail
    assert core.admin_prepare_change(2, *args) == ({"disabled": 0}, True)
    body.password = "sample"
    with pytest.raises(ValueError) as err:
        core.admin_prepare_change(2, *args)
    assert err.value.args[:2] == (409, "ldap_password")
    with pytest.raises(ValueError) as err:
        core.admin_prepare_change(1, *args)
    assert err.value.args[:2] == (409, "self")
