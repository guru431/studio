"""Снимки и повторная проверка настроек после получения удалённого идентификатора."""
from contextlib import closing
import sqlite3

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _contexts(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE settings(key PRIMARY KEY,value);
            CREATE TABLE cleaner_contexts(id,user_id,resource,item_id,connection_id,remote_id,base_url,token_enc,created);
            CREATE TABLE cleaner_route_contexts(id);
            CREATE TABLE cleaner_deletions(id,user_id,remote_id,base_url,token_enc,queued,route,retry_at);
            CREATE TABLE cleaner_manual_access(id INTEGER PRIMARY KEY,user_id,base_url,remote_owner,token_enc,
                                               active DEFAULT 1,UNIQUE(user_id,base_url,remote_owner));
        """)
        previous = api.cleaner_read_settings(None, None, ())
        config = dict(base_url="https://example.test", key="test", forced=False, web=True)
        api.cleaner_store_settings(db, config, previous, "value", "policy", str.encode)
        row = dict(db.execute("SELECT key,value FROM settings"))
        assert api.cleaner_read_settings(row, bytes.decode, (ValueError,)) == config | {"reenter": False}

        def invalid(_):
            raise ValueError()

        saved = api.cleaner_read_settings(row, invalid, (ValueError,))
        assert saved == previous | {"web": True, "reenter": True}
        changed = api.cleaner_read_settings(row | {"value": b"changed"}, invalid, (ValueError,))
        assert changed == previous | {"web": True, "forced": True, "reenter": True}
        key = ("chat", "c", 1)
        assert not api.cleaner_commit_route(db, key, 2, ("one", "a", 1), config, previous, (None, str.encode))
        assert not api.cleaner_commit_route(db, key, 2, ("two", "b", 2), config, config,
                                            (lambda *_: None, str.encode))
        assert api.cleaner_commit_route(db, key, 2, ("three", "c", 3), config, config,
                                        (lambda *_: 2, str.encode))
        assert api.cleaner_context_existing(db, key, config["base_url"], "test", bytes.decode, ValueError) == "c"
        assert api.cleaner_rejected_key(db, config["base_url"], 1, "other", bytes.decode, ValueError,
                                        (lambda: 7, 90)) == 0
        yield [tuple(r) for r in db.execute("SELECT * FROM cleaner_deletions ORDER BY id")]
        assert api.cleaner_rejected_key(db, config["base_url"], 1, "test", bytes.decode, ValueError,
                                        (lambda: 7, 90)) == 2
        api.cleaner_manual_activate(db, 2, config["base_url"], "first", b"first")
        api.cleaner_manual_activate(db, 2, config["base_url"], "second", b"second")
        api.cleaner_manual_activate(db, 2, config["base_url"], "first", b"updated")
        for table in ("cleaner_deletions", "cleaner_contexts", "cleaner_manual_access"):
            yield [tuple(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY id")]


def test_policy_integrity_and_changed_context_cleanup():
    assert list(_contexts(core)) == list(_contexts(reference))
