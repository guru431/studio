from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected, name
    return result


def test_rule_scope_and_empty_groups():
    for tool in (None, "", "поиск"):
        sql, args = same("access_query", 7, "mcp", 4, tool)
        assert sql.count("?") == len(args) == (7 if tool is None else 14)
    same("access_predicate", 7, "connection", "connections.id")
    for ids in ([], [1, 3, 1, 2]):
        for members in (True, False):
            same("access_ids", ids, members)
    assert same("access_rule_ids", []) is None
    assert same("access_rule_ids", [(None,)]) == []
    assert same("access_rule_ids", [(1,), (2,)]) == [1, 2]


def test_grant_scope_and_versioned_role_update():
    for platform in ("android", "linux"):
        for owner in (7, 9):
            row = {"user_id": owner, "platform": platform}
            for project in ("p", "q", None):
                for shared in (True, False):
                    same("grant_visible", row, 7, 2, project, shared, lambda uid, aid: ["p"])
                same("grant_query", 7, 2, project, "m.expires > ?", 90)
    for term in (None, "day"):
        same("grant_create", 2, "p", 7, 90, SimpleNamespace(term=term, role="editor"), {"day": 10})
    confirm, (_, args) = same("grant_update", 2, "p", 7, "editor", ("viewer", 10, None))
    assert confirm and args[-3:] == ("viewer", 10, None)


def test_grant_revocation_only_removes_matching_previews():
    grants = [(3, "p", 5), (3, "q", 6)]
    assert len(same("revoke_grants", grants)) == 8

    def close(api):
        open_queue = SimpleNamespace(full=lambda: False)
        busy = SimpleNamespace(full=lambda: True)
        pdfs = {5: ((3, "p", 7),), 6: ((4, "q", 7),)}
        views = {5: (1, 2, 3, "q"), 6: (1, 2, 3, "q")}
        queues = {(3, "c"): [open_queue, busy], (4, "c"): [open_queue]}
        assert api.revoke_previews(grants, pdfs, views, queues) == [open_queue]
        return pdfs, views

    assert close(core) == close(reference) == ({6: ((4, "q", 7),)}, {5: (1, 2, 3, "q")})


def test_mirror_orientation_and_legacy_rows():
    row = dict(id=11, a=2, b=5, state_a=b"left", state_b=b"right", synced=30, baseline=b"base")
    for x, y in ((2, 5), (5, 2)):
        for only_new in (True, False):
            same("mirror_pair_write", x, y, b"here", None, 30, only_new)
        same("mirror_legacy_pair", x, y, row)
        same("mirror_snapshot_query", x, y)
        same("mirror_pair_view", row, x, bytes, lambda *args: args)
    same("mirror_seal_states", (None,) * 4, {}, {}, lambda v: v, repr, 5)
    copy = dict(id=1, project=None, root=None, review_after_turn=False, auto=False)
    for review in (True, False):
        changes = same("merge_copy_writes", copy, dict(copy, id=2, project="p", root="r", name_key="n",
                                                       location=b"loc", auto=True, review_after_turn=review))
        assert len(changes) == 4 and ("review_after_turn" in changes[-1][0]) == review
