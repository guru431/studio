"""Проверка квитанций и смены адресатов двух одновременных ходов."""
from collections import deque
from types import SimpleNamespace
import json

import pytest

from studio_native import core


def test_quick_actions_search_and_deletion_origin(golden):
    legacy = {"title": "старое", "text": "x"}
    saved = {"title": "новое", "text": "abc"}
    for data in (None, "bad", "null", "[]", json.dumps([saved, legacy]), json.dumps([saved, {}])):
        golden(core.agent_actions, data, [legacy], legacy)
    agent = {"id": 8, "name": "телефон"}
    for error in (None, "offline", "unsupported", {"code": "closed"}, {"code": "other"}):
        golden(core.agent_search_page, agent, None, error, {})
    row = {"project": "a"*16, "chat": "aaaaaaaa-0000-0000-0000-000000000000", "tag": "studio"}
    golden(core.agent_search_page, agent, {"items": [None, row], "complete": True}, None, {"claude": ()})
    for listed in (None, {}, [None, row], [row | {"tag": "other"}]):
        golden(core.studio_session, listed, row["chat"])
    for ids in (["a"*16], ["a"*16, "b"*15], ["a"*16, "A"*16]):
        golden(core.recovered_ids, ids)
    recent = deque([3, 4, 5])
    for now in (62, 63, 64):
        golden.check("chat_quota", core.chat_quota(recent, now, 2))
        golden.check("recent", list(recent))


def test_turn_and_steer_receipts_and_attachment_identity(golden):
    body = SimpleNamespace(text="x", model=None, effort="high", access="auto", mode="queue", replace_message_id="m")
    key = (12, 42, "a"*16, "aaaaaaaa-0000-0000-0000-000000000000", "studio", "b"*32)
    images, files = [{"data": "image"}], [{"data": "attachment"}]
    for op in ("turn", "steer"):
        for hello in (None, {}, {"android_v1": True}, {"steer_receipts": True},
                      {"android_v1": True, "steer_receipts": True}):
            args = (op, body, {"android_mode": "observe"}, hello, key, images, files)
            out = core.agent_turn_request(*args)
            golden.check("agent_turn_request", out)
            assert out["images"] is images and out["attachments"] is files
        with pytest.raises(ValueError, match="идентификатор"):
            core.agent_turn_request(op, body, {}, {"android_v1": True}, None, [], [])


def test_reservations_identity_eviction_and_rollback():
    key = (2, "p", "chat")
    turns = {key: "old", "other": 1, "last": 2}
    first, second = SimpleNamespace(), SimpleNamespace()
    previous = core.reserve_turn(turns, key, first, 2)
    assert previous == "old" and list(turns) == ["last", key]
    assert core.reserve_turn(turns, key, second, 2) is first
    core.restore_turn(turns, key, first, previous)
    assert turns[key] is second
    core.restore_turn(turns, key, second, first)
    assert turns[key] is first


def test_sync_waits_for_matching_accepted_turn():
    key, request = (3, "p", "c"), object()
    intent = SimpleNamespace(turn="active", project="p", request=request)
    for recovered in (False, True):
        for turn in (None, "active", "other"):
            for status in ("done", "stopped", "error"):
                frame = {"project": "p", "chat": "c", "turn": turn, "e": {"status": status}}
                args = (SimpleNamespace, 3, frame, recovered)
                pending = {key: intent}
                matched = turn == "active" or (turn is None and not recovered)
                expected = request if matched and status == "done" else None
                assert core.sync_intent(pending, *args) is expected
                assert pending == ({} if matched else {key: intent})
