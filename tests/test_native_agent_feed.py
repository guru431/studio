"""Карточки телефонов и компьютеров, доступные проекты и наблюдение за ходом."""
import re
from types import SimpleNamespace

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(name, *args):
    expected = getattr(reference, name)(*args)
    assert getattr(core, name)(*args) == expected
    return expected


def test_devices_filter_foreign_phones_and_model_refresh():
    def row(i, user, platform):
        return dict(id=i, user_id=user, name="device", platform=platform, has_pin=1, cc_version="x",
                    projects_root="/private", created=0, last_seen=12)

    rows = [row(1, 1, "linux"), row(2, 2, "android"), row(3, 1, "android"), row(4, 2, "linux"), row(5, 1, "win32")]
    hello = dict(studio=True, studio_install="ready", codex_models=True, project_activity=True,
                 deepseek={"models": [], "settings": {"profile": "desktop"}})
    links = {i: SimpleNamespace(hello=hello, studio_warning=None, studio_verified={"model": "m"}) for i in range(1, 5)}
    engines = ("codex", "deepseek")
    out = _same("agent_devices", rows, links, 1, {1}, {"models": []}, {"version": "0.1.0"}, {"version": "0.3.0"},
                {"images": 4, "attachments": 8}, {"images": 12, "attachments": 12}, engines)
    assert [i["id"] for i in out["items"]] == [1, 3, 4, 5]
    assert out["items"][1]["latest_version"] == "0.3.0"
    assert out["items"][2]["projects_root"] == "" and "studio" not in out["items"][2]
    _same("refresh_targets", rows, links, 1, engines)
    _same("activity_devices", rows, links)
    _same("device_events", rows, len(rows))
    _same("device_events", [], 2)


def test_activity_sessions_filter_unread_and_recheck_membership():
    since = _same("activity_grants", [("a", 100), ("b", 200)], ["a"])
    assert since == {"a": 100}
    marks = [dict(project=p, chat=c, finished=400, revision="v") for p, c in [("a", "1"), ("a", "2"), ("b", "3")]]
    items, projects = _same("activity_sessions", {}, {}, re.compile("a"), re.compile("b"), marks, {"1"})
    assert projects == {"a", "b"}
    assert [i["chat"] for i in _same("activity_visible", items, ["b"])] == ["3"]
    _same("activity_visible", items, None)


def test_agent_feed_waits_for_snapshot_and_hides_overlay():
    for shared, studio in [(False, False), (True, False), (False, True)]:
        feeds = [impl.AgentFeed(True, shared, studio, 10.0) for impl in (reference, core)]
        for kind, now, event in [("ev", 10.5, {"k": "text"}), ("ping", 10.6, None), ("ev", 11.6, {"k": "snapshot", "overlay": 5}),
                                 ("ev", 11.7, {"k": "text", "n": float("inf")}), ("ev", 12.7, {"k": "done"})]:
            outcomes = [(feed.needs_check(kind, now, 1), feed.emit(kind, event, 42)) for feed in feeds]
            assert outcomes[0] == outcomes[1]
        assert feeds[1].emit("closed", None, 42) == ("event: closed\ndata: {}\n\n", True)


def test_preview_expiry_and_other_session():
    for impl in (reference, core):
        pdf = {i: ((1, "p", "path", "session"), b"x", 1, i) for i in (0, 1)}
        views = {i: ("token", "session", 1, "p", "<h1>", None, False, i+30) for i in (0, 1)}
        impl.expire_agent_previews(pdf, 30, 30)
        impl.expire_agent_previews(views, 30, None)
        assert set(pdf) == set(views) == {1}
        for cache, is_pdf in [(pdf, True), (views, False)]:
            impl.forget_agent_preview(cache, 1, "other", is_pdf)
            assert cache
            impl.forget_agent_preview(cache, 1, "session", is_pdf)
            assert not cache
