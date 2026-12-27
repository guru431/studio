"""Слияние историй и передача только подтверждённых правок."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference


pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(name, *args):
    expected = getattr(reference, name)(*args)
    assert getattr(core, name)(*args) == expected
    return expected


def test_relink_keeps_overwritten_history_and_orders_pair_sides():
    row = {"a": 2, "b": 3, "state_a": b"peer", "state_b": b"mine", "synced": 12}
    kept = {"a": 1, "b": 2, "state_a": b"own", "state_b": b"old", "synced": 10}
    assert _same("mirror_relink", 1, 3, row, kept) == ([b"mine", b"own"], (2, b"old"), (2, b"mine", b"peer", 12))
    assert _same("mirror_relink", 2, 3, row, None) == ([b"mine", b"peer"], None, None)
    for when in (None, 0, 10, 11):
        for other in (None, 0, 10, 11):
            _same("mirror_relink", 1, 3, row | {"synced": when}, kept | {"synced": other})
    _same("mirror_relink", 1, 2, row, None)


def test_exclusions_and_unknown_address():
    mine = {"id": 2, "root": None, "auto": 0, "review_after_turn": 1}
    for policy in (None, ([], []), (["a"], ["*.tmp"])):
        _same("mirror_listing", mine, [1], policy, False)
        _same("mirror_rules", policy, (["b", "a"], []), 2)
        _same("mirror_rules", (["c"], []), policy, 2)
    _same("mirror_listing", None, [], None, True)
    with pytest.raises(ValueError):
        core.mirror_rules((["a"], []), (["b"], []), 1)
    row = {"grp": 2, "project": "p", "root": "f", "name_key": "k", "location": b"v"}
    for latest in (None, row.copy(), row | {"location": b"w"}):
        _same("mirror_same_address", row, latest)
    for status in ("unsupported", "offline", {"code": "pin_locked"}, {"code": "unsupported"}, {"code": "timeout"}):
        _same("mirror_probe", {"id": 1, "name": "a"}, status, None, ({}, {}, {}), set(), None, str.lower)
    for metadata in (True, False):
        _same("mirror_destination", {"folder": "a", "entries": [], "exists": 1}, metadata)
    with pytest.raises(ValueError):
        core.mirror_destination({"folder": ""}, True)


def test_mirror_targets_and_eviction_keep_running_transfers():
    rows = [{"id": i, "agent": i // 2} for i in range(10)]
    for running in (True, False):
        _same("mirror_targets", rows[0], rows, {1: object()}, 3, running)
    expected, actual = {}, {}
    for dest in range(3):
        left = core.mirror_started(actual, 15, dest, 2, {})
        right = reference.mirror_started(expected, 15, dest, 2, {})
        if dest == 1:
            left["state"] = right["state"] = "done"
        assert actual == expected
    assert list(actual) == [(15, 0), (15, 2)]
    for outgoing in (True, False):
        for copy in (0, 1, 2, 15):
            _same("mirror_running", actual, copy, outgoing)


def test_review_does_not_apply_missing_conflicting_or_removed_files():
    enabled = {"review_after_turn": 0, "auto": 1}
    review = {"review_after_turn": 1, "auto": 0}
    plan = {"exists": True, "conflicts": 0, "deletions": 0}
    for updates, remove, patch in (({}, [], {}), ({"x": 1}, [], {"conflicts": 1}), ({}, [], {"exists": False}),
                                   ({}, ["x"], {"deletions": 1})):
        comparison = SimpleNamespace(updates=updates, remove=remove, result=plan | patch)
        for original in (enabled, review):
            for source in (None, enabled, review, enabled | {"auto": 0}):
                _same("mirror_auto_action", original, source, comparison)


def test_confirmed_updates_and_paths_held_back():
    old, new = ["file", "a"*64, 10, 0], ["file", "b"*64, 20, 0]
    comparison = SimpleNamespace(entries={"x": new, "y": new}, raw={"x": new, "y": new}, current={"x": old, "y": old},
                                 pair=SimpleNamespace(state_x={"y": old}, state_y={"x": old, "y": old}),
                                 result={"changes": [["x"], ["y"]]}, revisions={"x": "a"*32})
    x, y, revisions = _same("mirror_states", comparison, {"x": new}, [], {"x": "b"*32})
    assert x["y"] == old and y["y"] == old and revisions == {"x": "b"*32}
