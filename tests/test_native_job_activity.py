"""Проверка выборки пользователей и фильтрации очереди после чтения результатов."""
from copy import deepcopy
from types import SimpleNamespace as Obj

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    result = getattr(core, name)(*args)
    assert result == expected and original == args
    return result


def test_active_accounts_include_initiator_and_legacy_owner():
    photos = [Obj(kind="description", finished_at=None, user_id=2), Obj(kind="description", finished_at=0, user_id=9)]
    sessions = [Obj(turns=[1], acc=Obj(user_id=3)), Obj(turns=[])]
    turns = {(i, "p", "c"): Obj(user_id=v) for i, v in enumerate([4, None, 9])}
    users = same("activity_users", [(1,), (2,)], photos, {"description"}, sessions, turns,
                 {0: Obj(user_id=8), 1: Obj(user_id=5)}, [("f", {"owner": 6}, {"state": "running"})], {"running"})
    assert users == set(range(1, 7))


def test_waiting_expiry_visibility_and_order():
    for hidden in (True, False):
        waiting = {("v", "old"): (3, 0), ("v", "own"): (2, 1), ("v", "new"): (3, 2)}
        found = same("activity_waiting", 2, [(11, None, 3)], [(5, 6, 7, "device", 2)], waiting, hidden, 10, 9)
        assert [x["id"] for x in found] == ([] if hidden else ["owui/v/own"]) + ["code/5/6/7", "chat/11"]
        assert found[-1]["title"] == "" and ("v", "old") not in waiting and ("v", "new") in waiting


def test_history_filters_and_job_markers():
    queues = {"chat": {}, "speech": {}}
    rows = [{"id": str(i), "section": section} for i, section in enumerate(("chat", "speech", "chat"))]
    assert same("activity_media", rows, "1", queues, ["done", "running", "queued", "running"]) == [rows[1]]
    assert queues["media"] == {"queued": 1, "running": 2}
    assert same("activity_page", rows, queues, {"chat"}, 2) == {
        "items": [rows[1]], "more": True, "queues": {"speech": {}, "media": queues["media"]}}
    assert same("activity_answers", {"a": (3, "", 8), "b": (4, "", 9)}, 3, 8) == {"a": (3, "", 8)}
    assert same("activity_title", "песня 😀 текст", 8) == "песня 😀…"
    item = {}
    same("activity_speech", item, "one", 0, {"detail": "cancelled"})
    assert item["state"] == "error" and item["id"] == "one"
