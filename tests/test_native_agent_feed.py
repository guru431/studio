"""Карточки телефонов и компьютеров, доступные проекты и наблюдение за ходом."""
import re
from types import SimpleNamespace

from studio_native import core


def test_devices_filter_foreign_phones_and_model_refresh(golden):
    def row(i, user, platform):
        return dict(id=i, user_id=user, name="device", platform=platform, has_pin=1, cc_version="x",
                    projects_root="/private", created=0, last_seen=12)

    rows = [row(1, 1, "linux"), row(2, 2, "android"), row(3, 1, "android"), row(4, 2, "linux"), row(5, 1, "win32")]
    hello = dict(studio=True, studio_install="ready", codex_models=True, project_activity=True,
                 deepseek={"models": [], "settings": {"profile": "desktop"}})
    links = {i: SimpleNamespace(hello=hello, studio_warning=None, studio_verified={"model": "m"}) for i in range(1, 5)}
    engines = ("codex", "deepseek")
    out = golden(core.agent_devices, rows, links, 1, {1}, {"models": []}, {"version": "0.1.0"}, {"version": "0.3.0"},
                {"images": 4, "attachments": 8}, {"images": 12, "attachments": 12}, engines)
    assert [i["id"] for i in out["items"]] == [1, 3, 4, 5]
    assert out["items"][1]["latest_version"] == "0.3.0"
    assert out["items"][1]["android_projects"] is False
    assert all("android_projects" not in item for item in out["items"] if item["platform"] != "android")
    assert out["items"][2]["projects_root"] == "" and "studio" not in out["items"][2]
    golden(core.refresh_targets, rows, links, 1, engines)
    golden(core.activity_devices, rows, links)
    golden(core.device_events, rows, len(rows))
    assert core.device_events([], 2) == {'items': [], 'next': None}


def test_activity_sessions_filter_unread_and_recheck_membership(golden):
    since = core.activity_grants([("a", 100), ("b", 200)], ["a"])
    assert since == {'a': 100}
    assert since == {"a": 100}
    marks = [dict(project=p, chat=c, finished=400, revision="v") for p, c in [("a", "1"), ("a", "2"), ("b", "3")]]
    items, projects = golden(core.activity_sessions, {}, {}, re.compile("a"), re.compile("b"), marks, {"1"})
    assert projects == {"a", "b"}
    assert [i["chat"] for i in golden(core.activity_visible, items, ["b"])] == ["3"]
    golden(core.activity_visible, items, None)


def test_agent_feed_waits_for_snapshot_and_hides_overlay(golden):
    for shared, studio in [(False, False), (True, False), (False, True)]:
        feed = core.AgentFeed(True, shared, studio, 10.0)
        for kind, now, event in [("ev", 10.5, {"k": "text"}), ("ping", 10.6, None), ("ev", 11.6, {"k": "snapshot", "overlay": 5}),
                                 ("ev", 11.7, {"k": "text", "n": float("inf")}), ("ev", 12.7, {"k": "done"})]:
            golden.check("feed", (feed.needs_check(kind, now, 1), feed.emit(kind, event, 42)))
        assert feed.emit("closed", None, 42) == ("event: closed\ndata: {}\n\n", True)


def test_preview_expiry_and_other_session():
    pdf = {i: ((1, "p", "path", "session"), b"x", 1, i) for i in (0, 1)}
    views = {i: ("token", "session", 1, "p", "<h1>", None, False, i+30) for i in (0, 1)}
    core.expire_agent_previews(pdf, 30, 30)
    core.expire_agent_previews(views, 30, None)
    assert set(pdf) == set(views) == {1}
    for cache, is_pdf in [(pdf, True), (views, False)]:
        core.forget_agent_preview(cache, 1, "other", is_pdf)
        assert cache
        core.forget_agent_preview(cache, 1, "session", is_pdf)
        assert not cache
