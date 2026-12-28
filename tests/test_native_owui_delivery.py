"""Совместимость состояния выдачи Open WebUI с эталоном."""
import asyncio
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_account_credentials_and_refresh_retry_preserve_request_id():
    account = Record(user_id=3, label="имя", base_url="u", cert_pem=None, version="1", state="ok")
    same("owui_registration", account, b"a", b"b", 123.)
    same("owui_file_current", ("u", None, "ok"), account)
    assert not same("owui_file_current", ("u", "changed", "ok"), account)
    same("owui_watch_query", "session", 3, 10)
    same("owui_duplicate", [{"id": 2}], "x", None, lambda r: {"owui_user_id": "x"})
    for api in (core, reference):
        secret = Record(session_id="test", refresh_token="abc", pending_request_id=None)
        fresh, body = api.owui_refresh(secret, lambda: Record(hex="new"))
        assert fresh and body == {"refresh_token": "abc", "request_id": "new"}
        assert api.owui_refresh(secret, None) == (False, body)
        assert reference.json_decode(api.owui_secret(secret)) == vars(secret)
        cache = {}
        assert api.owui_token_put(cache, 3, {"token": "test"}, 100., 30) == "test"
        assert cache == {3: ("test", 130.)}
        attempts = {3: [10., 10.]}
        api.owui_attempt_finished(attempts, 3, 10., False)
        assert attempts == {3: [10.]}


def test_stream_checks_on_ping_and_finishes_after_relogin():
    def run(api):
        feed = api.OwuiFeed(0, 3)
        for t, event in [(1, {"type": "x", "text": "🙂"}), (2, None), (4, {"type": "y"}),
                         (5, {"type": "link", "state": "relogin"})]:
            yield feed.due(event, t), feed.frame(event)

    assert list(run(core)) == list(run(reference))
    for action, answers in (("answer", None), ("approve", {}), ("answer", {}), ("reject", None)):
        same("owui_resolve_body", Record(call_id="ask", action=action, answers=answers))
    same("owui_submitted", {"a": Record(model_dump=lambda: {"option": "a"})})


def test_socket_observers_and_chat_removal_do_not_revive_stale_link():
    class Watch:
        session = (2, "s")

    def run(api):
        links = {}
        waiting = {(1, "chat"): 1}
        acc = Record(id=1)
        link = api.owui_link_for(links, acc, lambda a: Record(
            acc=a, task=Record(done=lambda: False), turns={}, started={}, inactive={}, watchers=[], shown="up",
            hurry=lambda: None, _released=lambda: None, state="up", settled=asyncio.Event()))
        assert api.owui_link_for(links, acc, None) is link
        first, second = asyncio.Queue(1), asyncio.Queue(2)
        api.owui_listen(link, first)
        api.owui_listen(link, second)
        api.owui_publish(link.watchers, "message", asyncio.QueueFull)
        yield first.get_nowait(), second.get_nowait(), second.get_nowait()
        api.owui_unlisten(links, 1, first)
        yield len(link.watchers)
        for mid in ("m", "n"):
            api.owui_track(link, "chat", mid, 2)
        api.owui_track(link, "other", "o", 3)
        api.owui_forget_chat(links, waiting, 1, "chat")
        yield dict(link.turns), dict(link.started), waiting
        api.owui_untrack(link, "o")
        links[1] = object()
        api.owui_link_closed(links, link)
        yield link.state, link.settled.is_set(), len(links)
        watch = Watch()
        watches = {watch.session: {watch}}
        api.owui_detach(watches, watch)
        yield watches

    assert list(run(core)) == list(run(reference))
