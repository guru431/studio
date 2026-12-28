"""Сверка области видимости MCP и отката изменений сервера при отказе защиты."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _catalog(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE mcp_servers(id INTEGER PRIMARY KEY, user_id, name, url, secret_enc, enabled, protected,
                                     dialog_default, default_new_tool_policy);
            CREATE TABLE mcp_catalog_reviews(server_id, approved, observed);
            CREATE TABLE mcp_tool_policy(server_id, tool, open_world, confirm);
        """)
        fields = ("server", "https://example.test/a", b"before", 1, 0, 1, "confirm")
        sid = api.mcp_add_server(db, None, fields, 1)
        assert api.mcp_add_server(db, None, fields, 1) is None
        api.mcp_add_server(db, 3, fields, 1)
        api.mcp_add_server(db, 4, fields, 1)
        db.execute("INSERT INTO mcp_catalog_reviews VALUES (1, '{}', ?)", ('{"review":"one"}',))
        row = dict(mcp_ids="[3,2]", mcp_model_sid=None, mcp_off="[]")
        conn = SimpleNamespace(proxied=True, cleaner=False)
        gate = lambda uid: ("", ())
        assert api.mcp_dialog_set(db, 3, row, conn, 4, gate) == [2, 1]
        assert api.mcp_dialog_set(db, 3, row, None, 4, gate) == [2]
        restricted = lambda uid: (" AND id <> ?", (sid,))
        assert api.mcp_dialog_set(db, 3, row, conn, 4, restricted) == [2]
        prior = db.execute("SELECT * FROM mcp_servers WHERE id=?", (sid,)).fetchone()
        new = ("server", "https://example.test/b", b"after", 1, 1, 1, "confirm")

        def reject(identifier):
            raise RuntimeError()

        with pytest.raises(RuntimeError):
            api.mcp_change_server(db, None, sid, prior, new, True, reject)
        assert db.in_transaction
        assert prior == db.execute("SELECT * FROM mcp_servers WHERE id=?", (sid,)).fetchone()
        assert api.mcp_catalog_rule(db, sid) == ("confirm", {}, {"review": "one"})
        protected = []
        api.mcp_change_server(db, None, sid, prior, new, True, protected.append)
        assert protected == [sid]
        assert api.mcp_catalog_rule(db, sid) == ("confirm", {}, {})
        return [tuple(r) for r in db.execute("SELECT * FROM mcp_servers ORDER BY id")]


def test_catalog_gate_and_nested_savepoint():
    assert _catalog(core) == _catalog(reference)


def test_protected_tool_cannot_run_after_policy_change():
    item = {"enabled": True, "protected": False}
    chat = {"web": 1, "protected_used": 0, "mcp_tools_off": "{}"}
    session = SimpleNamespace(sid=5, owner_id=None)
    state = SimpleNamespace(uid=3, conn=None, _chat=lambda: chat, _allowed_source=lambda *_: True,
                            _offered=lambda _, spec, rules, web: (spec, None if web else "off"))
    sources = SimpleNamespace(dialog_servers=lambda *_: [5], tool_state=lambda _: ({}, {}), policy=lambda _: {})
    handlers = sources, lambda *_: True, lambda *_: item, lambda _: True
    args = state, session, "search", {"open_world": True, "confirm": None}, True, handlers
    assert core.mcp_call_access(*args) == reference.mcp_call_access(*args) == (item, chat)
    item["protected"] = True
    assert core.mcp_call_access(*args) == reference.mcp_call_access(*args) == "search"
    chat["protected_used"] = 1
    assert core.mcp_call_access(*args) == reference.mcp_call_access(*args) == "web"
    state._allowed_source = lambda *_: False
    assert core.mcp_call_access(*args) == reference.mcp_call_access(*args) == "protected"
    sources.tool_state = lambda _: ({5: {"search"}}, {})
    assert core.mcp_call_access(*args) == reference.mcp_call_access(*args) == "off"
