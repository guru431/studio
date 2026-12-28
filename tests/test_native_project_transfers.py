"""Проверки прав проекта, актуальности индекса и продолжения загрузки после ожидания."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import sqlite3
from types import SimpleNamespace

import pytest

import chat_projects
from studio_native import core, reference


@pytest.fixture(params=[reference] if core is reference else [reference, core])
def engine(request):
    return request.param


def test_index_checks_the_same_media_and_protection_at_commit(engine):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE users(id, disabled);
            CREATE TABLE chat_projects(id, user_id, file_search);
            CREATE TABLE chat_project_files(seq INTEGER PRIMARY KEY, id, project_id, user_id, media_id, name);
            CREATE TABLE media(id, user_id, size);
            CREATE TABLE project_file_fts(text);
            CREATE TABLE project_index_failures(file_id, media_id, tried_at);
            INSERT INTO users VALUES (7,0), (8,0);
            INSERT INTO chat_projects VALUES ('p',7,1);
            INSERT INTO media VALUES ('old',8,20), ('current',8,20);
            INSERT INTO chat_project_files VALUES (1,'f','p',8,'old','f.txt');
        """)
        old = engine.project_index_pending(db, 100, None, 0)
        db.execute("UPDATE chat_project_files SET media_id='current'")
        checks = lambda uid, mid: uid == 8 and mid == "current", lambda: 5
        engine.project_index_complete(db, 100, old, "stale", *checks)
        assert not db.execute("SELECT text FROM project_file_fts").fetchall()
        current = engine.project_index_pending(db, 100, "p", 0)
        engine.project_index_complete(db, 100, current, "restricted", *checks)
        assert db.execute("SELECT text FROM project_file_fts").fetchone()[0] == ""
        engine.project_index_change(db, "p", False)
        assert not engine.project_index_enabled(db, "p")
        assert not db.execute("SELECT text FROM project_file_fts").fetchall()
        assert db.in_transaction


def test_expired_editor_cannot_read_or_pin_inside_an_outer_transaction(engine):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE users(id, disabled);
            CREATE TABLE chat_projects(id, user_id, inbox);
            CREATE TABLE chat_project_members(project_id,user_id,role,expires);
            CREATE TABLE chat_project_pins(project_id,user_id,UNIQUE(project_id,user_id));
            INSERT INTO users VALUES (7,0), (8,0);
            INSERT INTO chat_projects VALUES ('p',7,0);
            INSERT INTO chat_project_members VALUES ('p',8,'editor',50);
            BEGIN;
        """)
        filters = chat_projects.PROJECTS, chat_projects.VISIBLE
        errors = LookupError, PermissionError

        def access(uid, pid, now=50):
            return engine.project_access_read(db, uid, pid, now, filters, True, errors)

        assert access(8, "p", 49)["role"] == "editor"
        with pytest.raises(LookupError):
            engine.project_pin_save(db, 8, "p", True, (lambda uid: None, access, LookupError))
        assert not db.execute("SELECT 1 FROM chat_project_pins").fetchall()
        assert db.execute("SELECT 1 FROM chat_project_members").fetchone()
        assert db.in_transaction
        db.commit()
        with pytest.raises(LookupError):
            access(8, "p")
        assert not db.execute("SELECT 1 FROM chat_project_members").fetchall()


def _upload(engine, partial):
    def error(status, code, message):
        return ValueError(message)

    timers = []

    def schedule(delay, discard, uid, item):
        timers.append((delay, uid))
        return SimpleNamespace(cancel=lambda: timers.append("cancelled"))

    checks = lambda _: None, lambda uid, pid, write: None, lambda pid, parent: None, error
    callbacks = lambda **_: BytesIO(), None, lambda: SimpleNamespace(call_later=schedule), None
    content = b"data"
    root = sha256(sha256(content).digest()).hexdigest()
    key = "p", None, "file.txt", 4, root
    item, digest = engine.project_receive_block(partial, 7, key, content, (0, 3, 100, 4), checks, callbacks)
    assert item["busy"] and partial[7] is item
    engine.project_write_block(item["file"], 0, content)
    return item, digest, (3, 4, root), error, timers


def test_cancel_during_block_write_never_closes_a_replacement(engine):
    partial = {}
    item, digest, bounds, error, timers = _upload(engine, partial)
    engine.project_discard_upload(partial, 7, item)
    assert not item["file"].closed and not partial and timers[-1] == "cancelled"
    replacement = partial[7] = {}
    engine.project_release_block(partial, 7, item, False)
    assert item["file"].closed
    with pytest.raises(ValueError, match="Повторите"):
        engine.project_accept_block(partial, 7, item, digest, bounds, error)
    assert partial[7] is replacement


def test_verified_block_is_rechecked_when_reading_and_released_after_consumption(engine):
    partial = {}
    item, digest, bounds, error, timers = _upload(engine, partial)
    engine.project_release_block(partial, 7, item, False)
    engine.project_accept_block(partial, 7, item, digest, bounds, error)
    assert item["busy"] and item["offset"] == 4
    stream = item["file"]
    stream.seek(0)
    assert engine.project_read_block(stream, 4, digest, error) == b"data"
    stream.seek(0)
    stream.write(b"oops")
    stream.seek(0)
    with pytest.raises(ValueError, match="контрольную сумму"):
        engine.project_read_block(stream, 4, digest, error)
    engine.project_release_block(partial, 7, item, True)
    assert not partial and stream.closed and timers[-1] == "cancelled"


def test_archive_checks_project_and_author_on_each_block(engine):
    calls = []
    hidden = set()
    policy = SimpleNamespace(stream_live=lambda *_: True, media_sections=lambda *_: {"ocr"}, hidden=lambda _: hidden)
    access = lambda uid, pid: calls.append((uid, pid))
    assets = {"file": (8, "mid")}
    checks = access, lambda uid, mid: False
    assert engine.project_zip_live(7, "p", "session", assets, "file", policy, checks)
    hidden.add("ocr")
    assert not engine.project_zip_live(7, "p", "session", assets, "file", policy, checks)
    assert calls == [(7, "p"), (7, "p")]
    policy.stream_live = lambda *_: False
    assert not engine.project_zip_live(7, "p", "session", assets, None, policy, checks)
    assert len(calls) == 2
