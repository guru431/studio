"""Контракты переходов соединения Open WebUI и завершения отправки."""
import asyncio
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    actual = getattr(core, name)(*args)
    assert actual == expected, name
    return actual


def test_socket_handshake_pings_and_callback_refusal():
    for frame in ("", "2", "40", '40{"sid":"a"}', "41", '44{"message":"x"}', "1", "42bad", '427["a",{}]',
                  '42["events",{"chat_id":"c","data":{"type":"chat:title","data":"字"}}]'):
        for connecting in (True, False):
            same("owui_socket_action", frame, connecting, "нет")
    for code in ("relogin", "not_found", "unsupported", "busy", []):
        for status in (404, 409, 422, 502):
            same("owui_link_failure", status, {"code": code})


def test_restart_transfers_state_and_only_settles_old_tasks():
    def run(api, status, ids):
        prev = SimpleNamespace(watchers=[1], turns={"a": "x", "b": "x"}, started={"a": 0., "b": 1.},
                               inactive={}, shown="up", since=1.)
        next_link = SimpleNamespace()
        api.owui_transfer_link(prev, next_link)
        api.owui_resume_tasks(next_link.turns, next_link.started, {"a", "missing"}, status, {"task_ids": ids})
        waiting = {(1, "x"): (1, 0), (1, "y"): (1, 0), (2, "x"): (1, 0)}
        api.owui_drop_waiting(waiting, 1)
        queue = asyncio.Queue(1)
        queue.put_nowait(1)
        closed = object()
        api.owui_watcher_close(queue, closed)
        assert queue.get_nowait() is closed
        assert next_link.turns["b"] == "x"
        return prev, next_link, waiting

    for status in (200, 404, 503):
        for ids in (None, [], ["new"]):
            assert run(core, status, ids) == run(reference, status, ids)


def test_freshness_stale_retries_and_upload_ownership():
    for current in (None, ("a", 19.), ("b", 20.)):
        for force in (False, True):
            for stale in (None, "a", "b"):
                same("owui_cached_token", current, lambda: 10., 10, force, stale)
    for status in (None, 200, 400, 401, 403, 404, 413, 422, 500):
        same("owui_draft_cleanup", 3, [{"id": "x"}, {"id": "z"}], status)
    for raw in ({}, {"queued": True}, {"queued": 1}, {"chat_id": "/bad"}, {"chat_id": "ok"}):
        for chat in (None, "existing"):
            same("owui_sent", raw, chat)
    for notice in ("ask", "done"):
        for error in (None, "ошибка"):
            event = dict(message_id="a", chat_id="c", error=error)
            same("owui_signal", 3, event, notice, "ask", ["ok", "failed"])
