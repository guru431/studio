"""Ограничения раздела, курсор фонового обхода, повтор передачи и выдача записей MCP."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _plans(api):
    tools = [{"name": "speak", "files": {}, "schema": {"properties": {"text": {"maxLength": 10}}}}]
    body = SimpleNamespace(voice_id=None, tool="speak", files={}, arguments={"text": "фраза " * 3, "unused": 7})
    select = lambda tool, args: None
    for limit in (1, 5):
        yield api.mcp_prepare_run(tools, body, True, True, (10, limit), select)
    body.files = {"other": True}
    yield api.mcp_prepare_run(tools, body, True, False, (10, 4), select)
    yield api.mcp_prepare_run([], body, False, False, (10, 4), select)


def test_run_validation_and_text_budget():
    plans = list(_plans(core))
    assert plans == list(_plans(reference))
    assert plans[0] == "parts" and plans[2:] == ["files", "tool"]
    assert plans[1][1] == {"text": plans[1][2][0]}


def _history(api):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE users(id, disabled);
            CREATE TABLE media(id, mime, size);
            CREATE TABLE mcp_section_jobs(id, user_id, section, server_id, server, tool, model, prompt, created, stamp,
                                          remote_id, status, result, error);
            CREATE TABLE mcp_section_files(job_id, user_id, media_id);
            CREATE TABLE chat_shares(user_id, item_kind, item_id);
            INSERT INTO media VALUES ('img','image/png',12);
            INSERT INTO users VALUES (1, 0), (2, 1);
            INSERT INTO chat_shares VALUES (1, 'images', 'img');
        """)
        session = SimpleNamespace(uid=1, sid=4)
        for rid, remote, uid in (("job", "r", 1), ("other", "s", 2), ("next", "x", 1), ("saved", None, 1)):
            session.uid = uid
            api.mcp_record_begin(db, rid, session, ("photo", "server", "tool"), ("model", "", {}),
                                 (5, "stamp", remote), ((None, None), lambda user, file: True))
        rows, cursor = api.mcp_active_records(db, (0.0, ""), 1)
        assert [r["id"] for r in rows] == ["job"]
        rows, cursor = api.mcp_active_records(db, cursor, 2)
        assert [r["id"] for r in rows] == ["next"] and cursor is None
        calls = []

        def finish(*args):
            calls.append(args)

        api.mcp_recover_records(db, "queue", finish)
        assert calls[0][0:2] == ("saved", "failed")
        for status in ("started", "completed", "failed", None):
            yield api.mcp_record_state(db, "job", {"status": status}, {"started"}, finish)
        yield calls
        files = [{"id": name, "name": name, "mime": "image/png"} for name in ("lost", "ok")]
        saved = {"retry_artifacts": files.copy(), "files": []}
        assert api.mcp_retry_record(db, "job", 1, saved, files[0], None) == 0
        assert api.mcp_retry_record(db, "job", 1, saved, files[1], "img") == 12
        api.mcp_close_retry(db, "job", saved)
        yield api.mcp_download_context(db, "job", 40)
        options = {"render"}, "1", 2
        assert api.mcp_record_page(db, 1, "photo", "other", False, options) is None
        yield api.mcp_record_page(db, 1, "photo", "", False, options)
        assert api.mcp_delete_record(db, 1, "photo", "job") == ["img"]
        assert db.execute("SELECT COUNT(*) FROM chat_shares").fetchone()[0] == 0


def test_history_recovery_ownership_and_retry():
    assert list(_history(core)) == list(_history(reference))
