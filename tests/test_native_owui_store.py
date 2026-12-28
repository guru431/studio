"""Сверка ротации с повтором запроса и отключением учётки во время ожидания."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from owui_tokens import Secret
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _accounts(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE owui_accounts(id INTEGER PRIMARY KEY, user_id, label, base_url, who_enc, secret_enc, cert_pem,
                                       state, version, created, used);
            CREATE TABLE sessions(user_id, digest, expires);
            CREATE TABLE users(id, disabled);
            INSERT INTO sessions VALUES (1,'view',80);
            INSERT INTO users VALUES (1,0);
        """)
        account = SimpleNamespace(user_id=1, label="sample", base_url="https://example.test", cert_pem=None, version="1")
        found = {"id": "person", "name": "sample", "email": "sample@example.test"}
        response = {"session_id": "id", "refresh_token": "long", "token": "short"}
        tokens = {}
        cache = tokens, 60

        def get(aid):
            return db.execute("SELECT * FROM owui_accounts WHERE id=?", (aid,)).fetchone()

        def save(aid, secret):
            return db.execute("UPDATE owui_accounts SET secret_enc=? WHERE id=?",
                              (api.owui_secret(secret).encode(), aid)).rowcount > 0

        def load(aid):
            return Secret(**api.json_decode(get(aid)["secret_enc"]))

        aid = account.id = api.owui_add_account(db, account, found, response, (Secret, str.encode), cache, lambda: 5)
        yield api.owui_read_identity(get(aid), bytes.decode, ValueError)
        assert tokens == {aid: ("short", 65)}
        assert api.owui_guard_watch(db, "view", 1, aid, lambda: 5, lambda *_: False)
        assert not api.owui_guard_watch(db, "view", 1, aid, lambda: 80, lambda *_: False)
        assert not api.owui_guard_watch(db, "view", 1, aid, lambda: 5, lambda *_: True)
        args = db, aid, True, "short"
        fresh = lambda *_: None
        first = api.owui_begin_refresh(*args, (fresh, load, save, lambda: SimpleNamespace(hex="same")))
        assert load(aid).pending_request_id == "same"
        assert api.owui_begin_refresh(*args, (fresh, load, None, None)) == first
        renewed = dict(refresh_token="next", token="new")
        handlers = Secret, save, lambda: 12
        assert api.owui_complete_refresh(db, aid, first[0], renewed, handlers, cache) == "new"
        assert load(aid).pending_request_id is None and tokens == {aid: ("new", 72)}
        yield tuple(get(aid))
        db.execute("DELETE FROM owui_accounts")
        assert api.owui_complete_refresh(db, aid, first[0], response, handlers, cache) is None
        assert tokens == {aid: ("new", 72)}


def test_persistent_session_and_short_lived_token():
    assert list(_accounts(core)) == list(_accounts(reference))
