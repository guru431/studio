"""Совместимость квитанций и смены адресатов двух одновременных ходов."""
from collections import deque
from types import SimpleNamespace
import json

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(name, *args):
    assert getattr(core, name)(*args) == getattr(reference, name)(*args)


def test_quick_actions_search_and_deletion_origin():
    legacy = {"title": "старое", "text": "x"}
    saved = {"title": "новое", "text": "abc"}
    for data in (None, "bad", "null", "[]", json.dumps([saved, legacy]), json.dumps([saved, {}])):
        _same("agent_actions", data, [legacy], legacy)
    agent = {"id": 8, "name": "телефон"}
    for error in (None, "offline", "unsupported", {"code": "closed"}, {"code": "other"}):
        _same("agent_search_page", agent, None, error, {})
    row = {"project": "a"*16, "chat": "aaaaaaaa-0000-0000-0000-000000000000", "tag": "studio"}
    _same("agent_search_page", agent, {"items": [None, row], "complete": True}, None, {"claude": ()})
    for listed in (None, {}, [None, row], [row | {"tag": "other"}]):
        _same("studio_session", listed, row["chat"])
    for ids in (["a"*16], ["a"*16, "b"*15], ["a"*16, "A"*16]):
        _same("recovered_ids", ids)
    recent, expected = deque([3, 4, 5]), deque([3, 4, 5])
    for now in (62, 63, 64):
        assert core.chat_quota(recent, now, 2) == reference.chat_quota(expected, now, 2)
        assert recent == expected


def test_turn_and_steer_receipts_and_attachment_identity():
    body = SimpleNamespace(text="x", model=None, effort="high", access="auto", mode="queue", replace_message_id="m")
    key = (12, 42, "a"*16, "aaaaaaaa-0000-0000-0000-000000000000", "studio", "b"*32)
    images, files = [{"data": "image"}], [{"data": "attachment"}]
    for op in ("turn", "steer"):
        for hello in (None, {}, {"android_v1": True}, {"steer_receipts": True},
                      {"android_v1": True, "steer_receipts": True}):
            args = (op, body, {"android_mode": "observe"}, hello, key, images, files)
            out = core.agent_turn_request(*args)
            assert out == reference.agent_turn_request(*args)
            assert out["images"] is images and out["attachments"] is files
        with pytest.raises(ValueError, match="идентификатор"):
            core.agent_turn_request(op, body, {}, {"android_v1": True}, None, [], [])


def test_reservations_identity_eviction_and_rollback():
    key = (2, "p", "chat")
    for impl in (reference, core):
        turns = {key: "old", "other": 1, "last": 2}
        first, second = SimpleNamespace(), SimpleNamespace()
        previous = impl.reserve_turn(turns, key, first, 2)
        assert previous == "old" and list(turns) == ["last", key]
        assert impl.reserve_turn(turns, key, second, 2) is first
        impl.restore_turn(turns, key, first, previous)
        assert turns[key] is second
        impl.restore_turn(turns, key, second, first)
        assert turns[key] is first


def test_sync_waits_for_matching_accepted_turn():
    key, request = (3, "p", "c"), object()
    intent = SimpleNamespace(turn="active", project="p", request=request)
    for recovered in (False, True):
        for turn in (None, "active", "other"):
            for status in ("done", "stopped", "error"):
                frame = {"project": "p", "chat": "c", "turn": turn, "e": {"status": status}}
                args = (SimpleNamespace, 3, frame, recovered)
                left, right = {key: intent}, {key: intent}
                assert core.sync_intent(left, *args) is reference.sync_intent(right, *args)
                assert left == right
