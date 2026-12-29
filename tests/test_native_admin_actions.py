"""Отказы панели до записи изменений и повторная проверка прав."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_allowlist_conflict_and_invalid_entry_do_not_publish():
    for module in reference, core:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE settings(key PRIMARY KEY, value)")
            first = "a.example.test:443"
            body = SimpleNamespace(entries=[first], expected_entries=["old"], comments={first: "Проверка"})

            def parse(value):
                if value == "bad":
                    raise ValueError
                return value

            upstream = SimpleNamespace(parse_entry=parse, allowlist=lambda: [])
            assert module.admin_update_addresses(conn, body, upstream, None) is None
            body.expected_entries = []
            body.entries.append("bad")
            with pytest.raises(ValueError):
                module.admin_update_addresses(conn, body, upstream, None)
            assert not conn.execute("SELECT * FROM settings").fetchall()
            body.entries.pop()
            assert module.admin_update_addresses(conn, body, upstream, None) == {
                "entries": [first], "comments": body.comments}


def test_directory_reactivation_requires_fresh_check():
    for module in reference, core:
        actor = SimpleNamespace(id=1)
        body = SimpleNamespace(disabled=False, is_admin=None, login=None, name=None, password=None)
        user = dict(disabled=True, ldap=True)
        args = user, actor, body, "", pytest.fail, pytest.fail
        assert module.admin_prepare_change(2, *args) == ({"disabled": 0}, True)
        body.password = "sample"
        with pytest.raises(ValueError) as err:
            module.admin_prepare_change(2, *args)
        assert err.value.args[:2] == (409, "ldap_password")
        with pytest.raises(ValueError) as err:
            module.admin_prepare_change(1, *args)
        assert err.value.args[:2] == (409, "self")
