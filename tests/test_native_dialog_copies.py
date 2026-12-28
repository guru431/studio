"""Сверка резервов открытия ссылки и восстановления режима SQLite при ошибке шифрования."""
from contextlib import closing
import sqlite3

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _attempts(api):
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chat_shares(id, user_id, sealed, snapshot, attempts, attempt_until, expires, views, viewed);
            CREATE TABLE chat_share_attempts(ip_hash PRIMARY KEY, attempts, until);
            CREATE TABLE chat_share_visitors(digest, share_id, expires);
            CREATE TABLE users(id, disabled);
            INSERT INTO users VALUES (1,0);
            INSERT INTO chat_shares VALUES ('s',1,NULL,'{}',0,0,500,0,NULL);
            PRAGMA secure_delete=OFF;
        """)

        def fail(_):
            raise ValueError()

        with pytest.raises(ValueError):
            api.share_seal_existing(db, fail, "-")
        assert db.execute("PRAGMA secure_delete").fetchone()[0] == 0
        assert api.share_seal_existing(db, str.encode, "-") == 1
        assert api.share_seal_existing(db, fail, "-") == 0

        def lookup(sid):
            return db.execute("SELECT * FROM chat_shares WHERE id=?", (sid,)).fetchone()

        args = db, 20, "ip", (100, 25, 4, 2), lookup, "s", str
        assert api.share_reserve_attempt(*args)[1] == 1
        assert api.share_reserve_attempt(*args)[1] == 2
        assert api.share_reserve_attempt(*args) is None
        api.share_release_attempt(db, "s", "ip", 20, 100, None)
        assert lookup("s")["views"] == 0
        assert api.share_release_attempt(db, "s", "ip", 20, 100, (lambda: "token", str)) == "token"
        yield dict(lookup("s"))
        yield dict(api.share_read_visitor(db, "", "token", lambda: 21))
        assert api.share_read_visitor(db, "", "token", lambda: 120) == "expired"
        assert api.share_read_visitor(db, "", "token", lambda: 500) is None


def test_seal_attempts_and_expiring_visitor():
    assert list(_attempts(core)) == list(_attempts(reference))
