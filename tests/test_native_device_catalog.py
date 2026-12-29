"""Проверки полей привязки и представления моста владельцу и участнику."""
from copy import deepcopy

import pytest

from studio_native import core


def test_enrollment_unicode_codes_and_rotation(golden):
    data = {"login": " УЧЁТКА ", "password": " abc ", "name": " Телефон 🐱 ", "code": "0"*32, "rotate_to": "a"*64}
    assert golden(core.enrollment_fields, data, 64, True)[:3] == ("учётка", " abc ", "Телефон 🐱")
    for patch in ({"login": 1}, {"name": "a"*65}, {"name": " "}, {"name": "a\ud800"}, {"name": "a\u200b"},
                  {"code": 123}, {"code": "0"*33}, {"rotate_to": None}, {"rotate_to": "A"*64}, {"rotate_to": "a"*63}):
        for rotate in (False, True):
            golden(core.enrollment_fields, data | patch, 64, rotate)
    golden(core.enrollment_fields, None, 64, False)


def test_device_owner_phone_and_shared_settings(golden):
    hello = {"studio": True, "studio_install": "ready", "desktop_touch": True,
             "deepseek": {"models": [1], "settings": {"profile": "desktop"}}}
    card = {"projects_root": "example", "has_pin": True, "deepseek": hello["deepseek"], "antigravity_usage": True}
    for owner, phone, allowed, warning in [(True, False, True, None), (True, False, True, "network"),
                                           (True, True, True, None), (False, False, False, None),
                                           (False, False, True, "network")]:
        args = (hello, owner, phone, {"models": []}, allowed, warning, {"model": "x"}, {"version": "0.3.0"})
        out = core.device_details(dict(card), *args)
        golden.check("device_details", out)
        if not owner:
            assert "settings" not in out["deepseek"] and not out["has_pin"]
            assert "studio_verified" not in out and "studio_warning" not in out
        if phone:
            assert out["desktop_touch"] and out["latest_version"] == "0.3.0"
        assert "settings" in hello["deepseek"]


def test_catalog_update_checks_frame_before_mutating_hello(golden):
    old = {"claude_installed": False, "antigravity": {"models": [2]}}
    for engine, data in [("claude", {"models": [1], "efforts": ["high"]}), ("codex", {"models": [3]}),
                         ("antigravity", None), ("opencode", None)]:
        hello, frames = deepcopy(old), []

        def parse(frame):
            frames.append(frame)
            return frame

        core.refresh_catalog(hello, engine, {engine: data}, parse)
        golden.check("refresh", (hello, frames))

    def invalid(_):
        raise ValueError("invalid")

    hello = deepcopy(old)
    with pytest.raises(ValueError):
        core.refresh_catalog(hello, "claude", {}, invalid)
    assert hello == old


def test_device_event_filter_bindings_and_limits(golden):
    for kinds in (None, "login", "pin_ok,pin_fail", "pin_ok,", "", "a"*32, "a"*33, "x,y,z", "a?", "я"):
        for before in (None, 42):
            golden(core.device_event_filter, before, kinds, 2)
