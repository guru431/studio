"""Сверка выбора вложений и границ доступа, страницы и архива диалога."""
from contextlib import closing
import sqlite3

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _assets(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE messages(id, chat_id, role, created, unchosen, tools, model, transcript_consent);
            CREATE TABLE media(id, user_id, size, rel_path);
            CREATE TABLE attachments(id, user_id, message_id, media_id, name, created, source_transcript_id, cleaner_used);
            CREATE TABLE chat_media(id, user_id, chat_id, media_id, name, created, deleted);
            INSERT INTO messages VALUES ('u','chat','user',1,0,NULL,NULL,NULL),
                                        ('a','chat','assistant',1,0,NULL,'model',NULL),
                                        ('v','chat','user',2,0,NULL,NULL,NULL);
            INSERT INTO media VALUES ('one',1,10,'one'), ('two',1,3,'two');
            INSERT INTO attachments VALUES ('one',1,'u','one','one',1,'transcript',0),
                                           ('two',1,NULL,'two','two',3,NULL,1), ('other',2,NULL,'other','other',4,NULL,0);
        """)
        calls = []

        def require(*args):
            calls.append(args)

        assert api.dialog_open_uploads(db, 1, ["one"], False, True, require) == "gone"
        assert api.dialog_open_uploads(db, 1, ["other"], False, True, require) == "gone"
        assert api.dialog_open_uploads(db, 1, ["two"], False, False, require) == "cleaner"
        assert [r["id"] for r in api.dialog_open_uploads(db, 1, ["two", "two"], True, True, require)] == ["two"]
        consent = db, "chat", ("endpoint", 1), "model"
        assert api.dialog_transcript_consent(*consent, False) == (True, None)
        ask, recipient = api.dialog_transcript_consent(*consent, True)
        assert not ask and recipient
        db.execute("UPDATE messages SET transcript_consent = ? WHERE id='a'", (recipient,))
        assert api.dialog_transcript_consent(*consent, False) == (False, recipient)
        for before, since in (("v", None), (None, "u"), (None, None)):
            rows, cursor = api.dialog_page_rows(db, "chat", 1, before, since)
            yield [r["id"] for r in rows], cursor
        assert api.dialog_page_rows(db, "chat", 1, "other", None) is None
        assert api.dialog_archive_plan(db, "chat", 1, b"x", 10, require, None) is None
        yield api.dialog_archive_plan(db, "chat", 1, b"x", 11, require, None)
        yield calls


def test_pending_uploads_consent_and_size_limit():
    result = list(_assets(core))
    assert result == list(_assets(reference))
    assert result[-2] == ([("one", "one", 10, 1)], [])
