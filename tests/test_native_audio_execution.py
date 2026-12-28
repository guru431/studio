"""Выполнение запросов очередей и проверка прав между этапами работы с аудио."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace as Record

import pytest
from fastapi import HTTPException

from studio_native import core, reference


QUEUE_KEY = "COALESCE(queued, created)"


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE users(id, disabled);
            INSERT INTO users VALUES (1, 0), (2, 1);
            CREATE TABLE speeches(id, user_id, chat_id, chat_created, created, queued, state, deleted, detail);
            INSERT INTO speeches VALUES
                ('a1', 1, 'a', 20, 20, 7, 'queued', NULL, ''),
                ('a2', 1, 'a', 20, 20, NULL, 'done', NULL, ''),
                ('b1', 1, 'b', 20, 20, 3, 'queued', NULL, ''),
                ('c1', 1, 'c', 10, 10, NULL, 'done', NULL, ''),
                ('old', 1, 'a', 20, 10, NULL, 'done', 8, ''),
                ('other', 2, 'a', 20, 12, 1, 'queued', NULL, '');
        """)
        yield conn


def test_speech_page_keeps_tied_cursor_owner_and_global_queue_order(db):
    def render(row, position):
        return dict(id=row["id"], text=row["id"], voice_name="v", media_id=None, state=row["state"],
                    detail=position, parts=[], finished=None)

    def page(engine, cursor):
        return engine.speech_chat_page(db, engine.AudioDispatch("*", QUEUE_KEY), 1, cursor, render, {"done"})["items"]

    expected = page(reference, (None, None, 2))
    traced = []
    db.set_trace_callback(traced.append)
    actual = page(core, (None, None, 2))
    db.set_trace_callback(None)
    assert actual == expected
    assert [(item["id"], item["detail"]) for item in actual] == [("b", 1), ("a", 2)]
    assert [row[0] for row in actual[1]["revision"]] == ["a1", "a2"]
    if core is not reference:
        assert len(traced) == 2  # одна страница и общий порядок всех ожидающих
    assert page(core, (20, "b", 3)) == page(reference, (20, "b", 3)) == [actual[1], *page(core, (20, None, 1))]
    assert page(core, (10, "c", 1)) == []


@pytest.mark.parametrize("engine", [core, reference])
def test_claim_skips_changed_row_and_restores_its_own_epoch(db, engine):
    db.executescript("""
        CREATE TABLE transcripts(id, user_id, state, deleted, created, detail, connection_id, model, language,
                                 mcp_source, source_media_id, listen_media_id);
        INSERT INTO transcripts VALUES
            ('a', 1, 'queued', NULL, 1, '', 9, 'engine', 'ru', NULL, 'a.wav', NULL),
            ('b', 1, 'queued', NULL, 2, '', 9, 'engine', 'ru', NULL, 'b.wav', 'b.mp3'),
            ('c', 2, 'queued', NULL, 1, '', 8, 'engine', 'en', NULL, 'c.wav', NULL);
        CREATE TRIGGER taken BEFORE UPDATE OF state ON transcripts WHEN OLD.id = 'a' AND NEW.state = 'working'
        BEGIN UPDATE transcripts SET state = 'cancelled' WHERE id = 'a'; SELECT RAISE(IGNORE); END;
    """)
    dispatch = engine.AudioDispatch("*", None)
    epochs, jobs, launched = {}, {}, []
    engine.audio_resume_queues(db, dispatch, epochs, lambda uid: (uid, 4), launched.append)
    assert launched == [1] and epochs == {"a": (1, 4), "b": (1, 4)}
    epochs["b"] = (1, 5)
    times = iter((1., 2.))
    minutes, dub = {"b": "meeting"}, {"b": {"mode": "samples"}}
    engine_args = (lambda uid, cid, *, gate: (uid, cid, gate), HTTPException, Record)
    pending = (db, dispatch, 1, (epochs, jobs), engine_args, (times.__next__, minutes, dub), None)
    epoch, job = engine.audio_take_next(*pending)
    assert epoch == (1, 5) and jobs == {"b": job} and not epochs
    assert not minutes and not dub
    assert (job.id, job.stage_at, job.minutes_kind, job.dubbing) == ("b", 2., "meeting", {"mode": "samples"})
    assert job.conn == (1, 9, False) and job.listen_media_id == "b.mp3"
    assert engine.audio_take_next(*pending) is None
    engine.audio_store_stage(db, dispatch, job, "new", lambda: 8.)
    assert (job.stage, job.stage_at) == ("new", 8.)
    assert [tuple(row) for row in db.execute("SELECT id, state, detail FROM transcripts ORDER BY id")] == [
        ("a", "cancelled", ""), ("b", "working", "new"), ("c", "queued", "")]


def test_retry_keeps_saved_source_and_checks_every_recipient_before_writing():
    for engine in (core, reference):
        called = []
        row = dict(state="done", name="name", source_media_id="src", listen_media_id="listen", language="ru",
                   model="asr", mcp_source='{"server_id": 3}')
        body = Record(model_fields_set=set())
        config = ({"done"}, "queued", None)
        sections = Record(media_source_item=lambda *args: called.append(args),
                          require_repeat_target=lambda *args: called.append(args))
        lookup = (sections, None, lambda uid: called.append(uid))
        checks = (lambda _: False, None, lambda uid, mid: mid == "listen")
        enqueue = lambda *args, **kwargs: (args, kwargs)
        result = engine.transcript_repeat_job(None, 1, "id", row, body, config, lookup, (str, None), checks,
                                              (None, None, enqueue), HTTPException)
        source = {"server_id": 3}
        assert called == [(1, "transcribe", source), (1, "transcripts", "id", source, "src", "listen"), 1]
        assert result == ((1, None, "asr", "name", "src", "ru"), dict(listen="listen", mcp_source=source))


def test_audio_finish_ignores_stale_callback_and_cancel_marks_only_first_request():
    for engine in (core, reference):
        calls = []
        task = Record(cancel=lambda: calls.append("cancel"))
        old = Record(id="a", task=task, by_user=False)
        new = Record(id="a", task=task, by_user=False)
        jobs = {"a": new}
        engine.audio_finish_unstarted(jobs, old, "restart", None)
        assert jobs["a"] is new
        assert engine.audio_cancel_tasks([new], None) == [task] and new.by_user
        assert engine.audio_cancel_tasks([new], None) == [task]
        engine.audio_finish_unstarted(jobs, new, "restart", lambda *args: calls.append(args))
        assert not jobs and calls == ["cancel", ("a", "cancelled", "отменено")]


@pytest.mark.parametrize("engine", [core, reference])
def test_retired_voice_samples_use_owner_and_callers_transaction(db, engine):
    db.executescript("""
        CREATE TABLE media(id, user_id, rel_path);
        INSERT INTO media VALUES ('one',1,'a'), ('other',2,'b'), ('busy',1,'c');
    """)
    db.execute("BEGIN")
    recorded = []
    engine.voice_retire_unused(db, 1, ["one", "other", "busy"], lambda uid, mid: mid == "busy",
                               lambda uid, rows: recorded.append((uid, rows)))
    assert recorded == [(1, [("one", "a")])]
    assert {row[0] for row in db.execute("SELECT id FROM media")} == {"other", "busy"}
    db.rollback()
    assert db.execute("SELECT count(*) FROM media").fetchone()[0] == 3
