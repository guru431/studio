"""Повторная проверка доступа после ожидания ответа рабочего места."""
from contextlib import closing
from types import SimpleNamespace as Record

from fastapi import HTTPException
import pytest

import code_transport
import db
from studio_native import core


def test_revocation_closes_shared_feed_before_first_snapshot():
    seen = []

    def live(digest, scope, *, studio):
        seen.append((digest, scope, studio))
        return False

    feed = core.AgentFeed(True, True, False, 4.)
    item = "ev", {"k": "snapshot", "text": "private"}
    line, done = feed.receive(item, 3, (4., 1.), ("session", (8, "project"), live))
    assert done and line.startswith("event: closed") and "private" not in line
    assert seen == [("session", (8, "project"), False)]


def test_project_search_preserves_device_order_and_rechecks_session(schema_db):
    request = Record(state=Record(user=Record(id=7), digest="session"))
    devices = {aid: Record(hello={"chat_search_all": True}) for aid in (1, 3, 4)}
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema_db)
        conn.executemany("INSERT INTO users(id,login,name,pw_hash,created) VALUES(?,?,?,'hash',0)",
                         [(7, "owner", "Owner"), (8, "other", "Other")])
        conn.executemany("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(?,?,?, ?,0)",
                         [(i, 7 if i < 4 else 8, "computer", str(i)) for i in range(1, 5)])
        plan = core.WorkspaceSearch(conn, request, "  topic  ", devices, {}, code_transport._refuse)
    assert plan.query == "topic"
    assert [(i, agent["id"]) for i, agent in plan.active] == [(0, 1), (2, 3)]
    plan.received(*plan.active[1], HTTPException(409, {"code": "closed"}), {})
    plan.received(*plan.active[0], {"items": [], "complete": True}, {})
    with pytest.raises(HTTPException) as exc:
        plan.results(request, lambda _: False, code_transport._refuse)
    assert exc.value.detail["code"] == "closed"
    output = plan.results(request, lambda token: token == "session", code_transport._refuse)
    assert [(row["aid"], row["state"]) for row in output["items"]] == [(1, "ok"), (2, "offline"), (3, "closed")]
