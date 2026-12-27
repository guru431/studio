"""Выбор и фильтрация запросов моста до и после проверки сессии."""
from copy import deepcopy
import re

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _compare(name, *args):
    original = deepcopy(args)
    try:
        expected = getattr(reference, name)(*original)
    except ValueError as exc:
        with pytest.raises(ValueError) as actual:
            getattr(core, name)(*args)
        assert actual.value.args == exc.args
    else:
        assert getattr(core, name)(*args) == expected
        assert original == args


def test_bridge_utf8_in_keys_arrays_and_nested_values():
    value = {"text": "🚲", "upload": [{"payload": "A"*65536, "v": True}], "empty": (None, 42, 0.1)}
    for item in (value, {1: "int"}, {"v": ["\ud800"]}, {"q": {"\udfff": 42}}):
        _compare("bridge_arguments", item)
        for _ in range(70):
            item = [item]
        _compare("bridge_arguments", item)
    for window in (None, "0"*32, "a"*32, "A"*32, "\udfff", "a"*31):
        _compare("bridge_window", window)


def test_options_share_compatibility_and_omissions():
    hello = {"pin_timeout": True, "passive_requests": True, "unsent_recovery": True}
    for op in ("activity", "chats", "chat_search", "chat_search_all", "unsent_ack", "steer", "watch", "state", "subagents"):
        _compare("bridge_options", {}, hello, op, True, 4, 600, 300)
        _compare("bridge_options", {}, {}, op, True, 4, 300, 300)
    _compare("bridge_options", {}, {}, "watch", False, 4, 600, 300)


def test_members_receive_only_granted_items_and_never_mutate_owner_response():
    data = {"items": [{"pid": "x", "project": "y"}, {"project": "x", "engine": "studio"},
                      {"project": "x"}, 1, None], "settings": {"overlay": "secret", "a": 12}, "overlay": 5}
    before = deepcopy(data)
    for allowed in (None, [], ["x"]):
        for op in ("state", "projects", "activity", "chats"):
            _compare("bridge_visible", data, op, op in ("chats", "activity"), allowed)
    assert data == before
    assert core.bridge_visible(data, "activity", True, ["x"])["items"] == [{"project": "x"}]


def test_engine_on_desktop_and_android():
    row = {"project": "p", "engine": "studio"}
    for selected in (None, "studio", "codex"):
        for android in (True, False):
            _compare("bridge_engine", selected, "p", row, True, android)
            _compare("bridge_engine", selected, "q", row, True, android)
            _compare("bridge_engine", selected, "p", None, True, android)
            _compare("bridge_engine", selected, "p", None, False, android)
    for hello in (None, {}, {"studio": 1}, {"studio": True, "codex": {}}):
        for engine in ("studio", "codex", "pi", "deepseek", "antigravity", "opencode"):
            _compare("engine_error", hello, engine)


def test_subscription_and_version_selectors():
    links = {"opencode": [], "antigravity": []}
    models = {"opencode": (re.compile("[a-z]+"), "opencode_usage")}
    for hello in (None, {}, {"subscription_usage": True}, {"subscription_usage": True, "opencode_usage": True}):
        for engine, model in (("x", None), ("antigravity", None), ("antigravity", "a"), ("opencode", "a"), ("opencode", "1")):
            _compare("usage_options", hello, engine, model, links, models)
    for tool in ("x", "vscode", "all", "claude"):
        for installation in (None, "a"*24, "bad"):
            _compare("software_options", tool, installation, ("claude", "vscode"), re.compile("[a-f0-9]{24}"))
