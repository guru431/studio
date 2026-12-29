"""Выдача и однократное погашение почтовых кодов."""
from contextlib import closing
import hmac
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_mail_code_consumption_and_bridge_siblings():
    security = SimpleNamespace(derivation_seed=lambda: "example", new_token=lambda: "sample",
                               digest=lambda value: "digest:" + value)

    def verify(module, kind):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE email_tokens(digest TEXT, user_id INTEGER, kind TEXT)")
            token, key, _, secret = module.mail_token_values("hash", kind, "102030", security, hmac)
            db.executemany("INSERT INTO email_tokens VALUES (?,?,?)", [(key, 1, kind), ("other", 1, kind), ("user", 2, kind)])
            row = dict(user_id=1, secret_hash=secret, digest=key)
            events = []
            hooks = lambda _: 3, security, hmac, lambda *a, **kw: events.append((a, kw))

            def check(code):
                return module.mail_validate_code(db, row, token if kind == "login" else None, code, kind, "ip", hooks)

            assert check("wrong") == 3
            assert check("102030") is None
            assert check("102030") == 0
            assert events == [((1, "login_code_fail"), {"detail": kind, "ip": "ip"})]
            return db.execute("SELECT digest FROM email_tokens ORDER BY digest").fetchall()

    for module in reference, core:
        assert verify(module, "login") == [("other",), ("user",)]
        assert verify(module, "bridge") == [("user",)]
