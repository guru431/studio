"""Совместимость SQL и состояния чата с эталоном."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_draft_order_missing_rows_and_estimate():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE attachments(id TEXT PRIMARY KEY, user_id, message_id, kind, text)")
        db.executemany("INSERT INTO attachments VALUES (?,?,?,?,?)",
                       [("a", 1, None, "image", None), ("b", 1, None, "document", ""),
                        ("c", 1, None, "document", None), ("d", 2, None, "image", None), ("e", 1, 2, "image", None)])
        ids = ["b", "c", "a", "missing", "d", "b", "e"]
        for estimate, expected in [(False, ["b", "c", "a", None, None, None]), (True, ["b", "a"])]:
            assert same("draft_query", 1, [], estimate) is None
            query = same("draft_query", 1, ids, estimate)
            assert [r[0] for r in db.execute(*query)] == expected
    for data in (b"", b"RIFF", b"RIFFxxxxWEBP", b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"):
        same("chat_photo_header", data)
    for text in (None, "", "пример"):
        same("cleaner_documents", [{"kind": "image"}, {"kind": "document", "text": text}])


def test_dialog_query_bindings_and_update_order():
    target = {"created": 2.5, "rowid": 3}
    for flag in (True, False):
        same("dialog_last_query", "c", flag)
        same("dialog_history_query", "c", flag)
        same("dialog_skill_query", "c", target if flag else None)
        same("dialog_delete_query", "c", (2.5, 3), (2.5, 7) if flag else None)
        same("dialog_user_writes", "c", "u", "text", None, ("browser", "м"), 2.5,
             (target, ["1", "3"]) if flag else None)
        same("dialog_answer_writes", "c", ("u", "a"), ("server", "m"), 2.5, None, ("title", flag),
             ("request", "hash") if flag else None)
    same("dialog_variant_writes", "c", target)
    same("dialog_consent_query", "c", ("api", "тест", None, True), "m", (2.5, 3))
    same("dialog_finish_query", "a", "", "stopped", (None, None), None, ({}, None, 1, {"name": "字"}))
    same("dialog_patch_query", "c", {"title": "test", "pinned": 1, "mcp_off": "[]", "role_id": None})
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.dialog_patch_query("c", {"unexpected": True})


def test_move_preserves_protected_chats_and_stop_filters_tasks():
    rows = [dict(id="a", protected_used=0, mcp_ids=[]), dict(id="b", protected_used=1, mcp_ids=[]),
            dict(id="c", protected_used=0, mcp_ids=[1])]
    for trusted in (True, False):
        for proxied in (True, False):
            conn = Record(id=1, proxied=proxied, cleaner=False)
            result, _ = same("dialog_move_query", 1, conn, "model", rows, trusted, lambda uid, ids: ids)
            assert result["moved"] == 1 + trusted + proxied

    def run(api):
        streams = {i: Record(message_id=i, user_id=i // 2, chat_id=i // 3, card_wait=None if i == 1 else True,
                             gave_up=False) for i in range(5)}
        for filters in [(0, None, None, True), (None, 1, None, False), (1, None, 3, False)]:
            yield [st.message_id for st in api.dialog_streams(streams, *filters)]
        yield [i for i, st in streams.items() if st.gave_up]

    assert list(run(core)) == list(run(reference))
