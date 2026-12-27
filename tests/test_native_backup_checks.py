from pathlib import PureWindowsPath

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_retention_keeps_published_migration_when_timestamps_match():
    a, b, c = map(PureWindowsPath, ("a.db", "b.db", "c.db"))
    assert same("backup_retired", [c, a, b], [], c) == [a]
    assert same("backup_retired", [], [("2", a), ("1", b), ("2", c)], a) == [b]
    assert same("backup_retired", [b], [("2", a), ("2", c)], a) == [c]
    assert same("backup_retired", [c, b], [("2", a)], a) == [b]


def test_backup_checks_only_publish_counts_and_skip_newer_schema():
    for version in (0, 3, 5):
        reports = []
        for lib in (core, reference):
            out = {"problems": [], "credentials": {"ok": 0, "failed": 0}}
            assert lib.backup_integrity(out, ["ok"])
            assert lib.backup_schema(out, version, 4) == (version == 3)
            lib.backup_relations(out, 4, iter([1, 2]), 0)
            lib.backup_secrets(out, "credentials", "поля", iter([True, False, True]))
            assert lib.backup_space(out, 100, 110, 5)
            assert not lib.backup_space(out, 100, 109, 5)
            files = dict(present=0, mismatched=0, missing=0, checked=0)
            for size, regular in ((0, True), (1, False), (1, True), (None, False)):
                lib.backup_file(files, 1, size, regular)
            assert files == dict(present=1, mismatched=2, missing=1, checked=4)
            assert not lib.backup_integrity(out, [])
            reports.append(out)
        assert reports[0] == reports[1]
    same("management_pairs", " # a=b\r\n key =untrimmed = \ninvalid\x1cпроба=ok\nkey=  final ")
