"""Контракт между манифестами моста, планом и записью состояния пары."""
import pytest

from studio_native import core, reference


FILE = ["file", "a" * 64, 5, 0]
DIR = ["dir", "", 0, 0]
OLD = "0" * 32
NEW = "a" * 32


def test_missing_revision_is_a_change_only_for_capable_bridges():
    current = {"same": FILE, "changed": FILE, "absent": FILE, "new": FILE, "dir": DIR}
    known = {"same": OLD, "changed": OLD, "absent": OLD}
    stamps = {"same": OLD, "changed": NEW, "new": NEW}
    for api in (reference, core):
        assert api.mirror_revised(None, stamps, known) == set()
        assert api.mirror_revised(current, None, known) == set()
        assert api.mirror_revised(current, stamps, known) == {"changed", "absent", "new"}


def test_summary_distinguishes_empty_destination_and_counts_large_files():
    size = 2 ** 63 - 1
    entries = {path: ["file", FILE[1], size, 0] for path in ("a", "b", "c")}
    plan = (entries, ["old"], [["db", "skipped", False]], 2, 1)
    for current in (None, {}):
        args = ("token", current, "project", plan, {"db": "sqlite"})
        result = core.mirror_result(*args)
        assert result == reference.mirror_result(*args)
        assert result["exists"] is (current is not None)
        assert result["bytes"] == core.mirror_bytes(entries) == 3 * size


def test_transfer_validates_all_chunk_headers_and_encoded_lengths():
    reads = [["путь", 0, 0], ["file", 3, 5]]
    empty = ["путь", 0, ""]
    good = ["file", 3, "YWFhYWE="]
    for api in (reference, core):
        assert api.mirror_chunk_bytes(reads, [empty, good]) == 5
        for bad in (None, [empty], [good, empty], [empty, None], [empty, good[:2]],
                    [empty, ["file", 4, good[2]]], [empty, ["file", 3, "AAAA"]], [empty, ["file", 3, []]]):
            with pytest.raises(ValueError, match="chunk"):
                api.mirror_chunk_bytes(reads, bad)


def test_only_confirmed_revisions_survive_a_partial_transfer():
    changes = [[name, "changed"] for name in ("write", "keep", "remove", "bad", "dir", "skip")]
    updates = {"write": FILE, "bad": FILE, "dir": DIR}
    state = {"keep": FILE, "same": FILE, **updates}
    revisions = {name: OLD for name in ("keep", "same", "remove", "write", "gone", "bad")}
    reported = {"write": NEW, "bad": NEW.upper(), "keep": NEW, "dir": NEW, "same": NEW}
    args = (changes, updates, ["remove"], state)
    for api in (reference, core):
        assert api.mirror_confirmed(*args, revisions, reported) == ({"keep", "skip"}, {"same": OLD, "write": NEW})
        assert api.mirror_confirmed(*args, revisions, []) == ({"keep", "skip"}, {"same": OLD})
        assert api.mirror_confirmed(*args, None, reported) == ({"keep", "skip"}, {})


def test_group_union_checks_the_limit_after_deduplication():
    for api in (reference, core):
        assert api.mirror_union(["b", "a"], ["b", "c", "a"], 3) == ["b", "a", "c"]
        with pytest.raises(ValueError, match="limit"):
            api.mirror_union(["b", "a"], ["c"], 2)
