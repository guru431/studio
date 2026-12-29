"""Границы транзакций, выдача данных и отмена при переносе серверных операций."""
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace
import sqlite3

import pytest

import auth
import db
import sections
import state
from conftest import add_connection
from studio_native import core


def test_recovery_rolls_back_events_and_restores_the_application_connection(schema_db, tmp_path):
    path = tmp_path / "recovery.db"
    with closing(db.connect(":memory:")) as src, closing(db.connect(path)) as dst:
        src.deserialize(schema_db)
        src.execute("INSERT INTO users(id, login, name, pw_hash, created, email_codes) VALUES(1, 'user', 'x', 'x', 1, 1)")
        src.backup(dst)

    outer = object()
    state = SimpleNamespace(DB=outer)
    changes = []

    def record(uid, kind, *, detail):
        assert state.DB.in_transaction and detail == "operator"
        changes.append(kind)
        if len(changes) == 2:
            raise RuntimeError("journal failed")
        state.DB.execute("UPDATE users SET name='edited' WHERE id=?", (uid,))

    values = {"STUDIO_ACCOUNT_LOGIN": "User", "STUDIO_ACCOUNT_EMAIL": "test@example.com", "STUDIO_EMAIL_CODES": "off"}
    with pytest.raises(RuntimeError, match="journal failed"):
        core.operator_mail(values, True, auth.LOGIN_RE, str, lambda: SimpleNamespace(db_path=path), (db, state, record))
    assert state.DB is outer
    assert changes == ["email_change", "email_codes_off"]
    with closing(db.connect(path)) as conn:
        assert tuple(conn.execute("SELECT name,email,email_codes FROM users WHERE id=1").fetchone()) == ("x", None, 1)


def test_commit_failure_does_not_leave_a_transaction_or_a_changed_account():
    with closing(db.connect(":memory:")) as conn:
        conn.executescript("""
            PRAGMA foreign_keys = ON;
            CREATE TABLE parents(id INTEGER PRIMARY KEY);
            CREATE TABLE items(parent INTEGER REFERENCES parents(id) DEFERRABLE INITIALLY DEFERRED);
        """)
        with pytest.raises(sqlite3.IntegrityError):
            with core.WriteTransaction(conn, True, nested=False):
                conn.execute("INSERT INTO items VALUES(2)")
        assert not conn.in_transaction
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0


def test_nested_section_edit_is_owned_by_the_connection_transaction(studio):
    cid = add_connection(studio, chat_models=("before",))
    uid = state.DB.execute("SELECT user_id FROM connections WHERE id=?", (cid,)).fetchone()[0]
    with pytest.raises(RuntimeError, match="outer failure"):
        with state.transaction():
            sections.set_models(uid, "chat", cid, ["after"])
            sections.set_default(uid, "chat", cid, "after")
            assert sections.resolve(uid, "chat", None, None)[1] == "after"
            raise RuntimeError("outer failure")
    assert not state.DB.in_transaction
    assert sections.links(uid, "chat")[0].models == ("before",)
    assert sections.resolve(uid, "chat", None, None)[1] == "before"


def test_cleaner_inspection_never_requests_provider_urls_after_an_unavailable_route():
    plan = core.ProviderInspection(SimpleNamespace(routed=True), pytest.fail, (100, [], [], 10))
    for path in ("/models", "/cleaner/check"):
        assert plan.target() == ("cleaner", path)
        plan.accept({}, None, {}, pytest.fail, 300)
    assert plan.target() is None


def test_cleaner_stream_only_finishes_after_a_valid_done_payload():
    conn = SimpleNamespace(base_url="https://example.com")
    with pytest.raises(ValueError):
        core.CleanerEvents(conn, "R", {"item_id": "../path"})
    feed = core.CleanerEvents(conn, "R", {"item_id": "Answer1"})
    assert feed.url == "https://example.com/api/v1/chats/R/answers/Answer1/events"
    assert feed.feed("event: done") is None
    with pytest.raises(ValueError):
        feed.feed("data: false")
    assert feed.stop_path == "/chats/R/answers/Answer1/stop"
    assert feed.feed('data: {"status": "done"}') == ("done", {"status": "done"})
    assert feed.done and feed.stop_path is None


def test_cleaner_poll_keeps_the_original_job_and_checks_the_deadline():
    task = core.CleanerRedaction({"item_id": "J9"}, "C", lambda: 10)
    running = {"status": "running", "item_id": "different"}
    assert task.advance(running, lambda: 189) == ("/chats/C/items/J9", None)
    with pytest.raises(ValueError) as err:
        task.advance(running, lambda: 190)
    assert err.value.args[1] == 409
    assert task.advance({"deliverable": True, "sanitized": ""}, pytest.fail) == (None, "")


def test_archive_rechecks_after_reading_and_rejects_an_oversized_block():
    protected = set()
    live = {("session", 1)}
    checks = ("session", lambda digest, uid: (digest, uid) in live, PermissionError)
    archive = core.ArchiveDelivery(None, 1, None, SimpleNamespace(entry=lambda *args: b"header"), checks,
                                   pytest.fail, lambda uid, file: (uid, file) in protected)
    row = {"id": "test", "size": 6, "created": 5}
    assert archive.media_header(row, {"test": "test.bin"}, 0, 6) == b"header"
    file = BytesIO(b"abcdef")
    archive.block(row, file.read(archive.read_size(4)))
    assert archive.read_size(4) == 2
    protected.add((1, "test"))
    with pytest.raises(PermissionError):
        archive.block(row, file.read())
    protected.clear()
    with pytest.raises(OSError):
        archive.block(row, b"abc")
    live.clear()
    with pytest.raises(PermissionError):
        archive.read_size(4)
    with pytest.raises(PermissionError):
        archive.end()


def test_archive_creation_failure_releases_only_its_own_reservation():
    running = {}

    def fail(*args, **kwargs):
        assert running.get(7) is args[3]
        raise RuntimeError("stream")

    def release(uid, mark):
        assert running.pop(uid) is mark

    with pytest.raises(RuntimeError, match="stream"):
        core.archive_response(running, 7, (), [], "session", (fail, release, pytest.fail), (None,) * 4)
    assert not running
