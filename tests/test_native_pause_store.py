"""Сверка квитанции возобновления и удаления содержимого закрытой паузы."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _pause(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE chats(id, user_id);
            CREATE TABLE chat_pending(id, chat_id, message_id, kind, payload, view, created, resolved, outcome);
            CREATE TABLE messages(id, chat_id, role, content, status, via, created, unchosen, reasoning, reasoning_sec,
                                  usage, gen_ms, total_ms, tools, error);
            CREATE TABLE chat_turn_requests(chat_id, request_id, fingerprint, user_message_id, assistant_message_id);
            INSERT INTO chats VALUES ('c',1);
            INSERT INTO messages(id,chat_id,role,created) VALUES ('u','c','user',1);
            INSERT INTO messages(id,chat_id,role,content,status,via,created,unchosen)
                VALUES ('a','c','assistant','ответ','done','server',2,0);
        """)
        writes = []
        task = SimpleNamespace(chat_id="c", message_id="a", _step=writes.append, put=lambda *args: writes.append(args))
        payload, view = {"private": "текст"}, {"question": "вопрос"}

        def seal(text):
            return text.encode().hex().encode()

        handlers = seal, lambda: 10, lambda kind, _: {"kind": kind, "waiting": True}
        api.pending_save(db, "p", task, "ask", payload, view, handlers)
        assert task.paused == "p" and task.fresh
        assert writes[-1] == ("pending", {"id": "p", "kind": "ask", "question": "вопрос"})
        pending = db.execute("SELECT * FROM chat_pending").fetchone()
        assert "private" not in pending["payload"] and "private" not in pending["view"]
        yield tuple(pending)
        db.commit()
        body = SimpleNamespace(action="answer", request_id="request", answer="выбор")
        args = db, 1, "c", pending, body, "resolved=?, payload='', view=''"
        assert api.pending_reopen(*args, (lambda: 11, writes.append, 0)) == "streams"
        db.rollback()
        result = api.pending_reopen(*args, (lambda: 12, writes.append, 1))
        assert result[0] == "a" and result[2] == "u"
        assert api.pending_reopen(*args, (lambda: 13, None, 1)) is None
        assert tuple(db.execute("SELECT payload, view, resolved FROM chat_pending").fetchone()) == ("", "", 12)
        yield tuple(db.execute("SELECT * FROM chat_turn_requests").fetchone())
        yield tuple(db.execute("SELECT * FROM messages WHERE id='a'").fetchone())


def test_resume_rolls_back_quota_refusal_and_writes_one_receipt():
    assert list(_pause(core)) == list(_pause(reference))
