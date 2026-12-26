"""Контракт профиля, настроек и списка доступов с ядром Studio."""
import json

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args)
    return result


def test_profile_keeps_unknown_preferences_and_returns_only_public_fields():
    stored = '{"accent":"old","photo":"tiles","other":[1],"model_source_order":["mcp:2"]}'
    row = dict(id=1, login="alice", name="Алиса", email=None, theme="dark", timezone="UTC", screen_lock_timeout=90,
               computer_pin_timeout=60, password_reset=None, is_admin=0, email_codes=1, login_notice=1,
               screen_lock=1, exa_key=0, pin=1, ldap=0, memory_on=0, views=stored, code_defaults="{}",
               screen_lock_sections='["chat"]', internal=4)
    accents = ("orange", "blue")
    profile = same("account_profile", row, accents, True)
    assert profile["accent"] == "orange" and profile["managed_https"] is False
    assert "internal" not in profile and profile["views"] == {"photo": "tiles", "other": [1]}
    merged = same("profile_views", stored, {"accent": "blue"}, ["api:5", "mcp:2", "api:5"])
    assert merged["model_source_order"] == ["api:5", "mcp:2"]
    assert same("profile_views", stored, {}, None) == json.loads(stored)
    assert same("profile_views", stored, {}, [])["model_source_order"] == []
    assert same("account_profile", dict(row, views=json.dumps(merged), is_admin=1), accents, True)["managed_https"] is True


def test_profile_priorities_allow_previous_order_but_reject_gaps_and_duplicates():
    engines = ("claude", "codex", "opencode", "deepseek", "antigravity", "pi", "studio")
    stored = json.dumps({e: {"priority": i, "model": "m"} for i, e in enumerate(engines[:3], 1)})
    for engine, rank in [("studio", 3), ("pi", 5), ("claude", None)]:
        assert same("profile_defaults", stored, {engine: {"priority": rank}}, engines) is None
    merged = same("profile_defaults", stored, {"codex": {"model": None}}, engines)
    assert merged["codex"] == {"priority": 2, "model": None}
    assert same("profile_defaults", stored, {"studio": {"priority": 4}}, engines)["studio"]["priority"] == 4
    assert same("profile_defaults", "{}", {}, engines) == {}


def test_sessions_and_events_preserve_legacy_dates_and_stable_order():
    row = dict(current=False, created=None, device=None, browser=None, os=None, model=None, label=None, ip=None,
               push=1, ntfy=0, mobile=1)
    rows = [dict(row, id="a", active=None), dict(row, id="b", active=6.5), dict(row, id="c", active=6.5),
            dict(row, id="d", current=True, active=1, device="tablet")]
    items = same("account_sessions", rows)
    assert [i["id"] for i in items] == ["d", "b", "c", "a"]
    assert items[0]["device"] == "tablet" and items[1]["device"] == "phone"
    event = dict(id=4, created=2, kind="login", detail=None, device=None, session="d", ip=None, count=1, first=None)
    assert same("account_events", [event], "d", 1)["next"] == 4
    assert same("account_events", [event], "a", 2)["next"] is None


def test_access_distinguishes_unavailable_computers_and_deleted_projects():
    items = [None, {"pid": 7, "name": "a"}, {"pid": "x", "name": 2}, {"pid": "p", "name": "A"},
             {"pid": "p", "name": "Б"}]
    names = {3: same("account_project_names", items), 9: None, 2: {}}
    assert names[3] == {"p": "Б"}
    member = dict(project="p", user_id=4, login="alice", disabled=0, role="read", expires=None)
    members = [dict(member, agent_id=aid, computer="PC", created=1) for aid in (3, 9, 2)]
    share = dict(id="s", title="Title", item_id=None, item_kind=None, chat_id=None, session_id=None,
                 computer=None, project="p", created=1, expires=None, views=3, viewed=2, fails=0, trashed=1,
                 protected=0, user_id=1, agent_id=None, section=None)
    shares = [dict(share, agent_id=3), dict(share, chat_id="q"), dict(share, section="photo", item_id="i")]
    assert same("account_computers", members, shares) == [2, 3, 9]
    out = same("account_access", members, [dict(member, name="chat")], shares, names)
    assert [m["missing"] for m in out["members"]] == [False, None, True]
    assert [s["kind"] for s in out["shares"]] == ["code", "chat", "photo"]
    assert all("user_id" not in s for s in out["shares"])
