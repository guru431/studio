"""Очередь файлов и контроль владения записями при изменении галереи."""
from contextlib import closing
import sqlite3

import pytest

from studio_native import core, reference


@pytest.fixture(params=[reference, core])
def engine(request):
    return request.param


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript("""
            CREATE TABLE media(id PRIMARY KEY, user_id, rel_path, mime, size, has_thumb, download_name, created);
            CREATE TABLE purge(media_id PRIMARY KEY, user_id, rel_path, queued, tries INTEGER DEFAULT 0);
            CREATE TABLE settings(key PRIMARY KEY, value);
            CREATE TABLE videos(id, user_id, media_id, source_media_id, gateway_id, assembled_seconds, seconds,
                                seed, state, progress, detail, deleted, created);
            INSERT INTO videos VALUES ('v',1,'old','src','g',5,5,7,'working',10,'',NULL,4);
        """)
        yield conn


def test_sweep_guards_newer_schema_preserves_writers_and_requeues_failures(engine, db):
    for mid in ("a", "b", "c"):
        engine.media_assign(db, mid, 1, mid + ".png", ("image/png", 4, True, mid), 10)
    selection = "SELECT * FROM media WHERE created < ? ORDER BY id LIMIT ?"
    registry = {"videos": ("media_id", "source_media_id")}, {("purge", "media_id")}
    args = selection, {"c"}, lambda: 40, (20, 10)
    assert engine.media_sweep(db, 0, ({}, registry[1]), *args) == (None, 2)
    db.execute("PRAGMA user_version=1")
    assert engine.media_sweep(db, 0, registry, *args) == (None, 0)
    with engine.WriteTransaction(db, False):
        rows, unknown = engine.media_sweep(db, 1, registry, *args)
    assert not unknown and rows == [("a", "a.png"), ("b", "b.png")]
    assert engine.media_count_waiting(db, 1, {"b"}) == (1, 40)
    assert engine.media_mark_removed(db, rows, [rows[1]]) == 1
    assert tuple(db.execute("SELECT media_id, tries FROM purge").fetchone()) == ("b", 1)
    assert engine.media_batch_paths(db, 1, set()) == [rows[1]]
    assert engine.media_batch_paths(db, 2, set()) == []
    assert db.execute("SELECT id FROM media").fetchone()[0] == "c"


def test_rollback_restores_both_record_and_queue(engine, db):
    engine.media_assign(db, "a", 1, "a.png", ("image/png", 4, True, "a"), 10)
    assert engine.media_detach(db, 2, "a", None, None, None) is None
    with pytest.raises(sqlite3.IntegrityError):
        with engine.WriteTransaction(db, False):
            assert engine.media_detach(db, 1, "a", None, None, lambda: 20) == [("a", "a.png")]
            db.execute("INSERT INTO purge(media_id) VALUES ('a')")
    assert db.execute("SELECT id FROM media").fetchone()[0] == "a"
    assert engine.media_count_waiting(db, None, set()) == (0, None)


def test_video_prefix_replaces_owned_file_only_once(engine, db):
    row = db.execute("SELECT * FROM videos").fetchone()
    owned = {"new"}
    assert engine.video_prefix(db, row, "new", (10, 5, 8), "sending", "state='working'", owned)
    assert owned == {"old"}
    assert not engine.video_prefix(db, row, "late", (15, 5, 9), "sending", "state='working'", owned)
    assert engine.gallery_purge(db, 2, "v", False) is None
    assert engine.gallery_purge(db, 1, "v", False) == {"src", "new"}
