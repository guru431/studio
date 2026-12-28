"""Сверка записей зеркала, передачи и очистки с разработческой реализацией."""
from contextlib import closing
from types import SimpleNamespace

import pytest

import db
from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _store(module, schema):
    with closing(db.connect(":memory:")) as conn:
        conn.deserialize(schema)
        conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(9,'owner','Owner','hash',0)")
        conn.execute("BEGIN")
        conn.execute("INSERT INTO mirror_groups(id, user_id) VALUES(7, 9)")
        conn.executemany("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(?,9,?,?,0)",
                         [(5, "a", "x"), (6, "b", "y"), (7, "c", "z")])

        def seal(value):
            return module.json_encode(value).encode()

        module.mirror_write_policy(conn, 7, ["cache"], ["*.tmp"], b"marker", seal)
        assert module.mirror_exclusion_policy(conn, 7, module.json_decode) == (["cache"], ["*.tmp"])
        first = module.mirror_insert_copy(conn, 7, 5, "p", (None, None, None), str.casefold, seal)
        other = module.mirror_insert_copy(conn, 7, 6, "q", ("r", "Aa", "folder"), str.casefold, seal)
        snap = (None,) * 4
        blobs = b"first", b"second", b"old", b"new"
        assert module.mirror_commit_pair(conn, other, first, snap, blobs, 3.5, False) is True
        assert module.mirror_commit_pair(conn, other, first, snap, blobs, 4.5, False) is None
        assert module.mirror_commit_pair(conn, other, first, blobs, blobs, 4.5, True) is False
        assert module.mirror_held_blobs(conn, first) == [b"new", b"second"]
        assert module.mirror_held_blobs(conn, other) == [b"old", b"first"]
        jobs = {(first, other): {"state": "done"}, (other, 90): {}, (91, first): {}}
        module.mirror_forget_results(conn, jobs, None)
        assert list(jobs) == [(first, other)]
        listing = module.mirror_list_copies(conn, 5, {"grp": 7, "id": first, "root": None, "auto": 1,
                                                       "review_after_turn": 0}, {6: True}, jobs,
                                            lambda row: module.json_decode(row["location"]), (["x"], []))
        assert listing["items"][0]["synced"] == 3.5
        agents, own, groups = module.mirror_discovery(conn, 9, 5, "p", None)
        assert [row["id"] for row in agents] == [7] and own == 7
        module.mirror_forget_results(conn, jobs, first)
        assert jobs == {}
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute("SELECT id FROM mirror_groups WHERE id=7").fetchone() is None
        return listing, groups


def test_reversed_pairs_and_discovery_inside_caller_transaction(schema_db):
    assert _store(core, schema_db) == _store(reference, schema_db)


def test_savepoints_isolate_legacy_rows(schema_db):
    for module in (reference, core):
        with closing(db.connect(":memory:")) as conn:
            conn.deserialize(schema_db)
            conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(9,'owner','Owner','hash',0)")
            conn.executemany("INSERT INTO agents(id,user_id,name,key_hash,created) VALUES(?,9,?,?,0)",
                             [(i, f"agent{i}", f"key{i}") for i in range(2, 6)])
            conn.executemany("INSERT INTO project_mirrors(id,source,project,destination,root,name_key,location)"
                             " VALUES(?,5,'p',?,'r','a',x'00')", [(1, 2), (2, 3), (3, 4)])
            conn.execute("BEGIN")

            def adopt(row):
                conn.execute("INSERT INTO mirror_legacy(id) VALUES(?)", (row["id"],))
                if row["id"] == 2:
                    raise RuntimeError("private")

            assert module.mirror_adopt(conn, adopt) == (2, ["RuntimeError"])
            assert [r[0] for r in conn.execute("SELECT id FROM mirror_legacy ORDER BY id")] == [1, 3]
            assert conn.in_transaction
            conn.rollback()


def test_exclusion_checks_and_checkpoint_cover_both_sides():
    for module in (reference, core):
        calls = []

        def check(aid, flag):
            calls.append((aid, flag))

        assert not module.mirror_check_policy([4, 5], {5: True}, (["a"], ["b"]), ("paths", "globs"), check)
        assert not calls
        assert module.mirror_check_policy([4, 5, 4], None, (["a"], ["b"]), ("paths", "globs"), check)
        assert calls == [(4, "paths"), (5, "paths"), (4, "globs"), (5, "globs")]
        previous = SimpleNamespace(state_y=None, mark="x")
        comparison = SimpleNamespace(copy=5, current={}, updates={}, remove=[], revisions={}, pair=previous)
        assert module.mirror_checkpoint(4, comparison, None) == "seal"
        previous.state_y = {}
        assert module.mirror_checkpoint(4, comparison, lambda a, b: previous) == "revisions"
        assert module.mirror_checkpoint(4, comparison, lambda a, b: SimpleNamespace(mark="y")) is None


def test_transfer_keeps_one_selection_through_read_apply_and_history():
    def run(module):
        source = {"a": ["file", "1" * 64, 5, 0], "b": ["file", "2" * 64, 6, 0]}
        changes = [[name, "update", False, 0, True] for name in source]
        comparison = SimpleNamespace(
            result={"plan": "token", "changes": changes}, entries=source, raw=source, updates=source, remove=[],
            pair=SimpleNamespace(state_x=None, state_y=None), current={}, to={"root": "folder", "name": "docs"},
            exclude={"exclude": [".tmp"]}, revisions={}, platform="linux", source_platform="linux")

        def select(plan, selected, updates, remove):
            return module.mirror_selection(plan["changes"], selected.keep, False, updates, remove)

        with pytest.raises(ValueError, match="plan"):
            module.MirrorTransfer(comparison, SimpleNamespace(plan="stale"), select, 3)
        task = module.MirrorTransfer(comparison, SimpleNamespace(plan="token", keep=[1]), select, 3)
        progress = {}
        assert task.begin(progress) and progress == {"bytes": 0, "total": 5}
        assert list(task) == [[["a", 0, 3]], [["a", 3, 2]]]
        with pytest.raises(ValueError):
            task.chunks([["a", 0, 3]], {"chunks": [["b", 0, "YWJj"]]})
        assert task.application(comparison, {}, dict, module.portable_entries) is None
        args = task.application(comparison, source, dict, module.portable_entries)
        assert args["updates"] == {"a": source["a"]} and args["revisions"] and args["exclude"] == [".tmp"]
        states = task.states(comparison, {"a": "a" * 32, "b": "b" * 32})
        assert states[2] == {"a": "a" * 32}
        return args, states

    assert run(core) == run(reference)


def test_automatic_work_respects_occupied_devices_and_expired_session():
    def run(module, expired):
        rows = [{"id": n, "agent": n + 10} for n in range(1, 6)]
        transfers, results = {12: True}, {}
        work = module.mirror_after_turn(rows[0], rows, transfers, results, (3, 128), True, expired)
        assert (1, 2) not in results
        if expired:
            assert not work and len(results) == 3 and all(r["state"] == "failed" for r in results.values())
        else:
            assert [r["agent"] for r, _ in work] == [13, 14]
            assert all(progress is results[(1, item["id"])] for item, progress in work)
        return results

    for expired in (False, True):
        assert run(core, expired) == run(reference, expired)
