"""Контракт панели администратора с ядром Studio."""
from types import SimpleNamespace

import pytest

import auth
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args)
    return result


def test_admin_activity_respects_disabled_users_and_exact_cutoff():
    row = dict(id=1, login="alice", name="Алиса", email=None, is_admin=1, disabled=0, created=2,
               connections=3, ldap_guid="internal", access_groups='[[2,"Б"],[5,"А"]]',
               cleaner_oidc_subject="subject", last_activity=100)
    user = same("admin_user", row)
    assert user["groups"] == [2, 5] and user["group_names"] == ["Б", "А"]
    assert user["ldap"] and not {"ldap_guid", "cleaner_oidc_subject", "last_activity"}.intersection(user)
    rows = [row, dict(row, id=2, last_activity=101), dict(row, id=3, last_activity=None),
            dict(row, id=4, disabled=1, last_activity=101)]
    items = same("admin_users", rows, {3, 4}, {1, 4}, 3700, 3600, False)
    assert [item["activity"] for item in items] == ["inactive", "recent", "working", "inactive"]
    assert [item["online"] for item in items] == [True, False, False, False]
    assert not items[-1]["recently_active"] and all("cleaner_oidc_subject" not in item for item in items)
    assert same("admin_users", rows, {2}, set(), 3700, 3600, True)[1]["cleaner_oidc_subject"] == "subject"


def test_admin_patch_keeps_false_flags_and_reports_the_first_invalid_field():
    patch = same("admin_patch", "\x1cK.X ", " Имя\xa0", None, False, auth.LOGIN_RE)
    assert patch == {"login": "k.x", "name": "Имя", "disabled": 0} and type(patch["disabled"]) is int
    for impl in (core, reference):
        for login, field in [("я", "login"), ("x" * 33, "login"), (None, "name")]:
            with pytest.raises(ValueError, match=f"^{field}$"):
                impl.admin_patch(login, " \x1d", True, None, auth.LOGIN_RE)


def test_admin_storage_filters_internal_fields_and_handles_missing_backups():
    last = dict(ok=True, problems=0, at=80, backup_at=75, notified=True)
    state = same("admin_storage", (2, 30), None, last, last, 900, 100)
    assert state["copy"] == {"ok": True, "at": 80}
    assert state["check"]["age"] == 20 and not state["check"]["skipped"] and "notified" not in state["check"]
    assert same("admin_storage", (0, None), None, None, None, 900, 100)["check"] is None
    probe = (100, 200, 1, 99.5)
    assert same("admin_share", "ok", probe, 100)["backup"]["age"] == 0.5
    for count, expected in [(None, "unknown"), (0, "none")]:
        assert same("admin_share", "ok", (100, 200, count, None), 100)["backup"] == {"state": expected}
    for error in ("stalled", "down"):
        assert same("admin_share", error, None, None)["backup"] == {"state": "unknown"}


def test_allowlist_preserves_order_and_prefers_normalized_comment():
    pairs = [(" B ", "b"), ("A", "a"), ("A2", "a"), ("C", "c")]
    comments = {" B ": "first", "b": "normalized", "A": "second", "A2": "ignored", "other": "old"}
    assert same("admin_allowlist", pairs, comments) == {
        "entries": ["b", "a", "c"], "comments": {"b": "normalized", "a": "second"}}


def test_admin_mcp_policy_distinguishes_inherit_from_false():
    rules = {"z": dict(open_world=0, confirm=None), "a": dict(open_world=None, confirm="never"),
             "b": dict(open_world=1, confirm='{"message":"test"}')}
    tools = same("admin_policy", rules)["tools"]
    assert list(tools) == ["a", "b", "z"]
    tools["inherit"] = {"open_world": None, "confirm": None}
    saved = same("admin_policy_rows", 8, {k: SimpleNamespace(**v) for k, v in tools.items()})
    assert saved == [(8, "a", None, "never"), (8, "b", 1, "true"), (8, "z", 0, None)]
