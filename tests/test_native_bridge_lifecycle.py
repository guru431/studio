"""Кадры моста, подписки по проекту и снятие карточек при переподключении."""
from types import SimpleNamespace
import json

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(name, *args):
    try:
        expected = getattr(reference, name)(*args)
    except ValueError as exc:
        with pytest.raises(ValueError) as error:
            getattr(core, name)(*args)
        assert error.value.args == exc.args
    else:
        assert getattr(core, name)(*args) == expected
        return expected


def test_frame_json_size_budget_and_old_surrogate():
    for text in ("{}", "null", "[1]", "broken", json.dumps({"k": ["x"]*20}),
                 json.dumps({"name": "\ud800", "data": "x"*65536}), json.dumps({"k": "x"*70000})):
        _same("bridge_frame_json", text, 12)


def test_welcome_status_and_channel_capabilities():
    for hello in ({}, {"android_v1": True, "studio_install": "ready", "studio": True},
                  {"studio_install": "installing", "completions": True}):
        _same("agent_welcome", 1, "x", "user", hello, None, "1.0", {"allowed": True})
        for kind in ("studio_api", "completions", "ev", "res", "invalid", "studio_check"):
            _same("bridge_frame_kind", {"t": kind, "id": "abc_1"}, hello)
        _same("bridge_frame_kind", {"t": "studio_check", "id": "/"}, hello)
    left, right = {"studio_install": "installing"}, {"studio_install": "installing"}
    for state in ("ready", "unknown", "error"):
        frame = {"t": "studio_status", "state": state}
        assert core.bridge_frame_kind(frame, left) == reference.bridge_frame_kind(frame, right)
        assert left == right


def test_project_events_and_android_notifications():
    project, chat = "a"*16, "11111111-2222-3333-4444-555555555555"
    watchers = {(1, chat): [SimpleNamespace(project=pid) for pid in (None, "other", project)]}
    for status in ("done", "stopped", "error", "skipped"):
        frame = {"project": project, "chat": chat, "project_name": "demo", "e": {"k": "done", "status": status}}
        done = _same("bridge_event_done", frame, {"done"})
        _same("bridge_event_done", frame, {"ask"})
        _same("bridge_push_body", frame, "host", True, {}, {"done": {"ru": "готово", "en": "done"}})
        out, targets = _same("bridge_event_targets", watchers, 1, frame, "abc" if done else None)
        assert len(targets) == 2 and ("attention" in out["e"]) == done
        assert "attention" not in frame["e"]


def test_unsubscribe_and_card_pruning_keep_other_session_and_offline_cards():
    class Queue:
        def __init__(self, value):
            self.session = value

    one, two = Queue("first"), Queue("other")
    watchers = {(1, "x"): {one, two}, (2, "y"): {one}}
    assert set(core.bridge_watchers(watchers, 1)) == {one, two}
    assert core.bridge_unsubscribe(watchers, "first") == [one, one]
    assert watchers == {(1, "x"): {two}}
    links = {1: SimpleNamespace(user_id=1, hello={"desktop": True}), 2: SimpleNamespace(user_id=1, hello={}),
             3: SimpleNamespace(user_id=2, hello={})}
    for computers in (True, False):
        _same("bridge_close_targets", links, 1, "session", computers)
    cards = {(1, "p", "x"): {"check": 0}, (1, "p", "y"): {"check": 1}, (9, "p", "z"): {"check": 0},
             (2, "p", "n"): {}}
    expected = dict(cards)
    assert core.bridge_reminders(cards, links, 60, 60) == reference.bridge_reminders(expected, links, 60, 60)
    assert cards == expected
    for received in (10, 9):
        core.bridge_prune_cards(cards, 1, {"open_asks": True}, received, 10)
        reference.bridge_prune_cards(expected, 1, {"open_asks": True}, received, 10)
        assert cards == expected and (9, "p", "z") in cards
    rows = [{"project": "p", "finished": 3}, {"project": "p", "finished": 4}, {"project": "q", "finished": 5}]
    assert _same("bridge_unread", rows, {"p": 4}) == [rows[1]]
