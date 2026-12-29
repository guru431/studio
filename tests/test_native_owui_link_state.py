"""Сверка замены сокета и задач, завершившихся до возврата отправки."""
from threading import Event
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_owui_reconnect_preserves_waiters():
    for module in reference, core:
        acc = SimpleNamespace(id=1)

        def create(account):
            link = SimpleNamespace(publish=lambda _: None)
            module.owui_start_link(link, account, 1, {}, 30, Event)
            link._set = lambda state: module.owui_switch_link(link, state)
            return link

        previous = create(acc)
        previous.turns["message"] = "chat"
        previous.watchers.append("watcher")
        links = {1: previous}
        assert module.owui_replace_link(links, acc, create) is previous
        assert not previous.watchers and not previous.turns
        assert links[1].watchers == ["watcher"] and links[1].turns == {"message": "chat"}
        assert links[1].state == "down"


def test_rekey_does_not_restore_already_closed_turn():
    for module in reference, core:
        link = SimpleNamespace(turns={"m": ""}, started={"m": 10}, inactive={"chat": 11},
                               _released=lambda: None)
        module.owui_set_chat(link, "m", "chat")
        assert not link.turns and not link.started and not link.inactive
