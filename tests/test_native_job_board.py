import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_history_filters_and_visible_cards():
    hidden = same("job_scans", ("SELECT id FROM closed WHERE uid=?", (4,)), 4, "origin='chat'")
    active, done = same("job_selection", "scans", "*", 4, ("working", "queued"), ("done",), hidden, (100, 40))
    assert active[1] == (4, "working", "queued", 4, 4)
    assert done[1] == (4, "done", 100, 4, 4, 40)
    cards = {(3, "p", "c"): {"at": 1}, (1, "q", "b"): {"at": 3}}
    links = {3: SimpleNamespace(user_id=8, name="A"), 1: SimpleNamespace(user_id=4, name="B")}
    assert not same("job_cards", 4, {"code"}, cards, links, None)
    assert len(same("job_cards", 4, set(), cards, links, lambda *_: "viewer")) == 1
    assert len(same("job_cards", 4, set(), cards, links, lambda *_: "editor")) == 2


def test_speech_chat_title_retry_and_latest_failure():
    groups = ([("p", dict(id="1", chat_id="p", state="queued", detail="", text="2"), 30)],
              [("q", dict(id="2", chat_id="q", state="done", detail="ok", text="3"), 1),
               ("3", dict(id="3", chat_id=None, state="done", detail="old", text="4"), 2)])
    query = same("speech_headers", 1, groups, 3, 10)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE speeches(user_id,chat_id,text,deleted,created,state,finished,detail)")
        conn.executemany("INSERT INTO speeches VALUES(?,?,?,?,?,?,?,?)", [
            (1, "p", "АБВГД", None, 1, "done", 2, ""),
            (1, "q", "A", None, 1, "error", 9, "early"),
            (1, "q", "B", None, 1, "error", 10, "failed"),
            (1, "q", "C", 1, 0, "error", 12, "deleted"),
            (2, "q", "D", None, 0, "error", 14, "hidden")])
        headers = conn.execute(*query).fetchall()
    panels = same("speech_panels", groups, headers, {}, lambda _: "queue",
                  lambda section, row, detail, title: dict(detail=detail, title=title), 3)
    assert panels[0] == dict(id="p", started=30, title="АБВ…", detail="queue")
    assert panels[1] == dict(id="q", started=1, title="A", state="error", detail="failed")
    assert panels[2] == dict(id="3", started=2, title="4", detail="old")
    assert same("speech_headers", 1, ([], []), 3, 10) is None


def test_trash_group_session_owner_deletion_time_and_bytes():
    kind = SimpleNamespace(table="clips", group="room", live="", part="", column="title",
                           files="SELECT media_id FROM clips WHERE id = :id")
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE clips(id, user_id, room, title, created, deleted, media_id)")
        conn.executemany("INSERT INTO clips VALUES(?,?,?,'title',1,?,?)", [
            ("a", 1, "x", 5, "ok"), ("b", 1, "x", 5, "foreign"), ("c", 1, "x", 6, "missing"),
            ("d", 2, "x", 5, "foreign"), ("e", 1, None, 5, None), ("f", 1, None, 5, None)])
        conn.execute("CREATE TABLE media(id, user_id, size)")
        conn.executemany("INSERT INTO media VALUES(?,?,?)", [("ok", 1, 100), ("foreign", 2, 200)])
        for ident, expected in [("a", ["a", "b"]), ("d", []), ("e", ["e"])]:
            query = same("recycle_group", kind, 1, ident, "")
            assert [r[0] for r in conn.execute(*query)] == expected
        sql = same("trash_query", kind, "", "")
        assert [r[-1] for r in conn.execute(sql, (1,))] == [100, 0, 0, 0, 0]
        same("recycle_candidates", kind, 1)
        same("recycle_expired", kind, 10)
        same("recycle_restore", kind, 1, ["a", "b"])
    for table in ("scans", "translations", "other"):
        kind.table = table
        same("recycle_locked", kind, 1, {"chat", "ocr", "translate"})
    kind.part = "hidden = 1"
    same("recycle_exclusions", kind, "t.id")
    same("gallery_space", "photos", "videos", {"video"}, 1, 20)
    failed = {"images": "state='error'", "videos": "state='failed'"}
    same("failed_counts", failed, 1)
    assert len(same("failed_writes", ["photo", "photo"], {"photo": "images"}, failed, 1, 100)) == 1
