from pathlib import PureWindowsPath

from studio_native import core


def test_retention_keeps_published_migration_when_timestamps_match():
    a, b, c = map(PureWindowsPath, ("a.db", "b.db", "c.db"))
    assert core.backup_retired([c, a, b], [], c) == [a]
    assert core.backup_retired([], [("2", a), ("1", b), ("2", c)], a) == [b]
    assert core.backup_retired([b], [("2", a), ("2", c)], a) == [c]
    assert core.backup_retired([c, b], [("2", a)], a) == [b]


def test_backup_checks_only_publish_counts_and_skip_newer_schema(golden):
    for version in (0, 3, 5):
        out = {"problems": [], "credentials": {"ok": 0, "failed": 0}}
        assert core.backup_integrity(out, ["ok"])
        assert core.backup_schema(out, version, 4) == (version == 3)
        core.backup_relations(out, 4, iter([1, 2]), 0)
        core.backup_secrets(out, "credentials", "поля", iter([True, False, True]))
        assert core.backup_space(out, 100, 110, 5)
        assert not core.backup_space(out, 100, 109, 5)
        files = dict(present=0, mismatched=0, missing=0, checked=0)
        for size, regular in ((0, True), (1, False), (1, True), (None, False)):
            core.backup_file(files, 1, size, regular)
        assert files == dict(present=1, mismatched=2, missing=1, checked=4)
        assert not core.backup_integrity(out, [])
        golden.check("backup_report", out)
    assert core.management_pairs(" # a=b\r\n key =untrimmed = \ninvalid\x1cпроба=ok\nkey=  final ") == {'key': '  final ', 'проба': 'ok'}
