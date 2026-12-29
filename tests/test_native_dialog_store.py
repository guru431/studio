"""Поддержка прежнего порядка записи ходов, расчёта окна и оценки вложений."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

from studio_native import core


def _history(api):
    rows = [dict(id="a", role="user", status="done", content="вопрос"),
            dict(id="b", role="assistant", status="done", content="ответ", tools=None, error=None),
            dict(id="c", role="user", status="done", content="сейчас")]
    atts = {"a": [dict(id="one", kind="document", name="первый", text="текст" * 10)],
            "c": [dict(id="two", kind="document", name="второй", text="новый" * 30),
                  dict(id="img", kind="image", media_id="photo")]}
    checks = ((), "слишком", "пропуск {}", 1, "убрано")

    def format_doc(file, cut):
        return (file["text"] if cut is None else cut) + "\n"

    history = api.TurnHistory(rows, atts, "c", "model", checks, None, (format_doc, str))
    ids = []
    yield history.compose(None, None, ids), ids
    yield history.compose(("замена", []), None, None)
    for budget in (None, 0, 5, 1200, 2000):
        actions = []
        params = "система", (budget, 1., 5, 20), ("базы", "...")

        def adopt(*args):
            actions.append(args[:3])

        result = history.plan(7, *params, (adopt, actions.append, False))
        if budget in (0, 5):
            assert not actions
        elif budget is None:
            assert result[0] == {"one", "two"}
        yield result, actions
        yield history.estimate(*params, ("черновик", atts["c"]), True)
        yield history.estimate(*params, ("черновик", atts["c"]), False)


def test_one_history_snapshot_serves_compose_preview_and_context(golden):
    golden.check("_history", list(_history(core)))


def _records(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chats(id, user_id, title, updated, protected_used, web, summary, summary_upto, summary_at);
            CREATE TABLE messages(id, chat_id, role, content, status, skill, via, model, created, alive_at,
                                  transcript_consent, unchosen DEFAULT 0, reasoning, reasoning_sec, error, usage,
                                  gen_ms, total_ms, applied_parameters);
            CREATE TABLE attachments(id, message_id);
            CREATE TABLE chat_turn_requests(chat_id, request_id, fingerprint, user_message_id, assistant_message_id);
            INSERT INTO chats VALUES ('c',1,NULL,0,0,1,NULL,NULL,NULL);
            INSERT INTO attachments VALUES ('free', NULL), ('used','prior');
        """)
        row = dict(id="c", title=None)
        body = SimpleNamespace(text="название", regenerate=False, request_id="reply")
        route = "server", "model"
        args = db, "c", ("a", None, ()), ("вопрос", None), route, 1
        db.execute("BEGIN")
        assert not api.dialog_write_user(*args, [{"id": "free"}, {"id": "used"}])
        db.rollback()
        assert api.dialog_write_user(*args, [{"id": "free"}])
        api.dialog_save_turn(db, row, body, (None, 10, lambda _: "digest"), ("a", "b"), route, (1, None, True))
        assert api.dialog_stream_limit(db, 1, 1)
        assert tuple(db.execute("SELECT title, web, protected_used FROM chats").fetchone()) == ("название", 0, 1)
        assert api.dialog_receipt(db, "c", "reply", body, lambda _: "other") == "request_conflict"
        yield api.dialog_receipt(db, "c", "reply", None, None)
        done = db, "c", "b", ("текст", "done", None), (None, None), (None, 4, 7, None), lambda: 10
        assert api.dialog_finalize(*done) and not api.dialog_finalize(*done)
        db.execute("UPDATE chats SET summary='итог',summary_upto='b'")
        user = db.execute("SELECT rowid, * FROM messages WHERE id='a'").fetchone()
        assert api.dialog_start_variant(db, "c", user) == "a"
        assert api.dialog_receipt(db, "c", "reply", None, None) == "request_gone"
        assert api.dialog_choose_variant(db, "c", "b", user)
        yield [tuple(r) for r in db.execute("SELECT * FROM messages ORDER BY rowid")]
        api.dialog_remove_turn(db, "c", user, lambda: 14)
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
        assert tuple(db.execute("SELECT summary, updated FROM chats").fetchone()) == (None, 14)


def test_variant_and_receipt_state_after_edit_and_remove(golden):
    golden.check("_records", list(_records(core)))


def _windows(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE model_facts(connection_id, model, window, ratio, updated, UNIQUE(connection_id, model));
        """)
        conn = SimpleNamespace(id=1, s06=False)
        params = db, conn, "model"
        for read, value in ((True, 8000), (False, None), (True, 6000)):
            yield api.dialog_model_window(*params, (None, 1024), (read, value), lambda c: True, lambda: 11)
        for chars in (2000, 2500):
            api.dialog_model_usage(*params, (chars, {"in": 1000}), (100, (1., 5.), 0.25), lambda c: True, lambda: 13)
        yield db.execute("SELECT * FROM model_facts").fetchall()


def test_window_fallback_and_ratio_update_different_columns():
    assert list(_windows(core)) == [8000, 8000, 6000, [(1, 'model', 6000, 2.125, 13)]]


def test_dialog_photos_use_saved_paths_and_keep_missing_entries(tmp_path):
    file = tmp_path / "photo"
    file.write_bytes(b"sample")

    def lookup(uid, mid):
        if mid == "removed":
            raise LookupError(mid)
        return {"mime": "image/png", "file": tmp_path / mid}

    args = 4, ("photo", "missing", "removed"), lookup, lambda row, _: row["file"], LookupError
    paths = core.dialog_photo_paths(*args)
    assert paths == {"photo": (tmp_path / "photo", "image/png"),
                     "missing": (tmp_path / "missing", "image/png"), "removed": (None, None)}
    assert core.dialog_photo_data(paths) == {'photo': 'data:image/png;base64,c2FtcGxl', 'missing': None, 'removed': None}
