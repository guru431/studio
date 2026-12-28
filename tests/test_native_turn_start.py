"""Подготовка контекста и параметров без раскрытия профиля общих подключений."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _settings(api):
    row = dict(id="c", role_id=None, project_id="p", web=1, sampling='{"temperature":0.4}', protected_used=0)
    conn = SimpleNamespace(id=1, shared=True, proxied=False, cleaner=False, routed=False)

    def system(uid, profiled, role, project):
        return "shared" if profiled is not None else "basic"

    handlers = (lambda *_: None), system, (lambda *_: {"max_tokens": 400}), (lambda *_: (True, {}))
    for proxied in (False, True):
        conn.proxied = proxied
        yield api.turn_profile_settings(5, row, conn, "model", handlers)
    conn.cleaner = True
    yield api.turn_profile_settings(5, row, conn, "model", handlers)
    for connection, enabled, protected in ((conn, True, 0), (None, True, 0), (None, False, 0), (None, True, 1)):
        yield api.turn_source_tools(5, row, connection, enabled, protected, lambda *_args, **kw: ["search"], lambda *_: [2])

    def summary(*args, mcp_model):
        return mcp_model

    for mcp in (True, False):
        yield api.turn_budget_check("rules", [{"role": "user", "content": "question"}],
                                    conn, (4, 1.0, 0, 2), mcp, summary)


def test_user_profile_visibility_and_tool_interlocks():
    results = list(_settings(core))
    assert results == list(_settings(reference))
    assert results[0] == ("basic", True, {"temperature": 0.4}, {"temperature": 0.4})
    assert results[1][3]["max_tokens"] == 400
    assert results[2][2] == {}
    assert results[3:7] == [([], [2]), (["search"], [2]), ([], []), ([], [2])]
    assert results[7][1] is None and results[8][1] > 4


def _preview(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE messages(id, chat_id, role, created, unchosen)")
        db.execute("INSERT INTO messages VALUES ('u','c','user',1,0)")
        db.execute("INSERT INTO messages VALUES ('a','c','assistant',2,0)")
        body = SimpleNamespace(edit=SimpleNamespace(id="u", last_id="a"), regenerate=False)

        def user(chat, ident):
            return {"id": ident}

        def compose(chat, ident, model, limit, replacement=None):
            return [ident, replacement]

        history = SimpleNamespace(compose=compose, _attachments=lambda _: {"u": [{"name": "old"}]})
        handlers = (lambda _: 2), (lambda *_: ("text", None)), (lambda edit, rows: rows[edit.id]), history
        edit = api.turn_edit_target(db, "c", body, user)
        yield api.turn_cleaner_preview(db, 3, "c", body, [{"kind": "image"}], ("model", None, edit), handlers)
        body.edit.last_id = "old"
        assert api.turn_edit_target(db, "c", body, user) == "stale"
        body.regenerate = True
        assert api.turn_edit_target(db, "c", body, user) == "invalid"
        body.edit = None
        yield api.turn_cleaner_preview(db, 3, "c", body, [], ("model", None, None), handlers)


def test_cleaner_uses_selected_variant_and_edited_files():
    preview = list(_preview(core))
    assert preview == list(_preview(reference))
    assert preview[0] == ["u", ("text", [{"name": "old"}, {"kind": "image"}])]
    assert preview[1] == ["u", None]
