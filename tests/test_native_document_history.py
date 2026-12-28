"""Правки OCR, готовые части перевода и повтор очереди после перезапуска."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE users(id, disabled);
            INSERT INTO users VALUES (1,0), (2,1);
            CREATE TABLE scans(id, user_id, state, detail, text, layer_prior, attachment_id, finished,
                               deleted, connection_id, mcp_source, created);
            INSERT INTO scans VALUES ('scan',1,'working','',NULL,NULL,'a',NULL,NULL,7,NULL,10);
            CREATE TABLE scan_pages(scan_id, n, state, text, recognized, detail);
            INSERT INTO scan_pages VALUES ('scan',1,'done','оригинал',NULL,NULL);
            CREATE TABLE attachments(id, message_id, text, chars);
            INSERT INTO attachments VALUES ('a',NULL,NULL,NULL);
            CREATE TABLE translations(id, user_id, kind, source, state, detail, finished, text, done_parts,
                                      connection_id, model, mcp_source, deleted, created);
            INSERT INTO translations VALUES ('t',1,'photo',NULL,'working','',NULL,NULL,0,8,'model',NULL,NULL,11);
            CREATE TABLE translation_parts(translation_id, n, source, sep, state, text, detail);
            INSERT INTO translation_parts VALUES ('t',1,'one',' ','waiting',NULL,NULL),
                                                 ('t',2,'two','','waiting',NULL,NULL);
        """)
        yield conn


def test_scan_finish_and_restore_do_not_rewrite_sent_message(db, engine):
    events = []
    handlers = {}, lambda *args: events.append(args), str
    engine.scan_complete(db, "scan", ("done", "ok", None), "0", lambda: 5., handlers, 3000)
    engine.scan_complete(db, "scan", ("error", "late", None), "0", lambda: 6., handlers, 3000)
    assert events == [("scans", "scan")]
    row = db.execute("SELECT * FROM scans").fetchone()
    assert row["text"] == "оригинал" and row["finished"] == 5
    labels = ("short", "partial"), "check"
    engine.scan_edit_page(db, row, 1, "правка", labels, 3000)
    draft = db.execute("SELECT text FROM attachments").fetchone()[0]
    assert "правка" in draft
    db.execute("UPDATE attachments SET message_id='sent'")
    engine.scan_edit_page(db, row, 1, None, labels, 3000)
    assert db.execute("SELECT text FROM scans").fetchone()[0] == "оригинал"
    assert db.execute("SELECT text FROM attachments").fetchone()[0] == draft


def test_translation_recovery_and_retry_preserve_partial_text(db, engine):
    events = []
    finish = lambda *args: events.append(args)
    reader = lambda uid, gate: (SimpleNamespace(id=77), "ocr")
    engine.translation_record_part(db, "t", 1, "один", None)
    engine.translation_record_part(db, "t", 2, None, "timeout")
    assert engine.translation_recover(db, finish, "restart", reader, lambda *args: events.append(args), HTTPException) == 1
    assert events == [("t", "error", "restart"), (1, 77)]
    assert engine.translation_finish(db, "t", "error", "timeout", 12.)
    assert not engine.translation_finish(db, "t", "done", "late", 13.)
    engine.translation_requeue(db, "t", "queued")
    row = db.execute("SELECT * FROM translations").fetchone()
    assert (row["text"], row["done_parts"], row["finished"]) == ("один", 1, None)
    assert [r[0] for r in db.execute("SELECT state FROM translation_parts ORDER BY n")] == ["done", "waiting"]
    resolve = lambda uid, row, gate: ("conn", row["model"], None)
    jobs = {}
    lanes = engine.translation_restore_queue(db, jobs, (resolve, reader, SimpleNamespace, lambda: 15.), finish,
                                             str.upper, HTTPException)
    assert lanes == {(1, "PHOTO")}
    assert jobs["t"].ocr_conn.id == 77 and jobs["t"].stage_at == 15.
