"""Записи речи и расшифровок на открытом соединении SQLite."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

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
            CREATE TABLE speeches(id, user_id, chat_id, state, media_id, previous, previous_media_id, finished, detail);
            INSERT INTO speeches VALUES ('one',1,'c','error',NULL,NULL,NULL,2,''), ('two',1,'c','queued','a',NULL,NULL,NULL,'');
            CREATE TABLE chat_shares(item_kind, item_id, user_id);
            INSERT INTO chat_shares VALUES ('speeches','two',1), ('speeches','two',2), ('chat','two',1);
            CREATE TABLE transcripts(id, user_id, source_media_id, listen_media_id, result_media_id, legacy_result, edits, text);
            INSERT INTO transcripts VALUES ('r',1,'a','b','b','{}','new',NULL);
            CREATE TABLE mcp_section_jobs(id, user_id, section);
            INSERT INTO mcp_section_jobs VALUES ('r',1,'transcribe'), ('r',2,'transcribe'), ('r',1,'video');
            CREATE TABLE transcript_files(transcript_id, user_id, media_id);
            INSERT INTO transcript_files VALUES ('r',1,'c'), ('r',2,'other');
            CREATE TABLE media(id, user_id, size, mime);
            INSERT INTO media VALUES ('b',1,12,'audio/mpeg');
        """)
        yield conn


def test_speech_chat_pending_failure_and_purge_scope(db, engine):
    failed = set()
    assert engine.speech_notification(db, "one", "error", failed) is None
    assert failed == {"c"}
    assert engine.audio_settle(db, "two", "done", "ok", 4., {}, "saved") == (True, None)
    assert engine.audio_settle(db, "two", "error", "interrupted", 5., {}, "saved") == (False, None)
    assert engine.speech_notification(db, "two", "done", failed) == ("c", True)
    assert not failed
    assert engine.speech_purge(db, 2, "two") is None
    assert engine.speech_purge(db, 1, "two")["media_id"] == "a"
    assert [tuple(x) for x in db.execute("SELECT item_kind, user_id FROM chat_shares")] == [("speeches", 2), ("chat", 1)]


def test_backfill_current_edits_source_and_purge_scope(db, engine):
    row = db.execute("SELECT * FROM transcripts").fetchone()
    assert engine.transcript_playback(db, 2, row) is None
    assert engine.transcript_playback(db, 1, row) == ("b", 12)
    assert engine.transcript_detach(db, 2, "r", "a", "b", None) is False
    assert engine.transcript_detach(db, 1, "r", "a", "b", lambda uid, mid: False)
    assert engine.transcript_backfill(db, "r", "raw", lambda r, data: r["edits"] + data) == 1
    assert engine.transcript_backfill(db, "r", "raw", lambda r, data: r["edits"] + data) == 0
    assert engine.transcript_purge(db, 2, "r") is None
    assert engine.transcript_purge(db, 1, "r") == {"b", "c"}
    assert engine.transcript_backfill(db, "r", "raw", None) == 0
    assert [tuple(x) for x in db.execute("SELECT user_id,section FROM mcp_section_jobs")] == [(2, "transcribe"), (1, "video")]


def test_voice_replacement_rollback_and_stale_sample(engine, db):
    db.executescript("""
        CREATE TABLE voice_samples(id, voice_id, user_id, ref_text, media_id, duration, created);
        CREATE TABLE voice_sample_trash(id, deleted);
        INSERT INTO voice_samples VALUES ('s','voice',1,'sample','a',5,1);
    """)

    def sample_of(*args):
        return db.execute("SELECT * FROM voice_samples WHERE id='s'").fetchone()

    def select(*args):
        raise ValueError("conflict")

    recording = "s", "b", "new", 10
    reads = lambda uid, voice: {"media_id": "a"}, sample_of, select
    limits = 10, lambda: 3, lambda: SimpleNamespace(hex="copy")
    with pytest.raises(ValueError, match="conflict"):
        with engine.WriteTransaction(db, False):
            engine.voice_save_recording(db, 1, "voice", recording, sample_of(), reads, limits)
    assert sample_of()["media_id"] == "a"
    assert db.execute("SELECT count(*) FROM voice_sample_trash").fetchone()[0] == 0
    assert engine.voice_save_recording(db, 1, "voice", recording, {"media_id": "different"}, reads, limits) is None
