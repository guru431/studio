"""Контракт команд восстановления и безопасной сводки для панели."""

import manage
from studio_native import core


def test_backup_summary_separates_database_health_and_omits_sensitive_details(golden):
    names = manage._BACKUP_NAMES
    report = golden(core.backup_report, names, True)
    report.update(schema_to=1, users=2, at=10.5, backup="private.db", problems=["private details"])
    report["files"].update(state="down", total=2, checked=1, missing=1, path="private")
    summary = golden(core.backup_summary, report, names, False, 15)
    assert summary == {"database_ok": True, "ok": False, "skipped": False, "problems": 1, "at": 15,
                       "backup_at": 10.5, "notified": False,
                       "files": {"state": "down", "total": 2, "checked": 1, "missing": 1, "mismatched": 0}}
    for change in (dict(users=0), dict(foreign_key_violations=1), {names[-1]: {"failed": 1}}):
        assert not golden(core.backup_summary, report | change, names, True, 15)["database_ok"]
    for flag in ("skipped", "ok"):
        partial = {"ok": False, "problems": [], flag: True}
        summary = golden(core.backup_summary, partial, names, False, 15)
        assert "files" not in summary and "database_ok" not in summary and summary["notified"]


def test_rehearsal_prioritizes_key_failure_and_keeps_counters_independent(golden):
    names = manage._BACKUP_NAMES
    report = golden(core.backup_report, names, False)
    assert core.rehearsal_issue(report, names) is None
    report["skipped"] = True
    assert core.rehearsal_issue(report, names) == "schema"
    report[names[-1]]["failed"] = 1
    assert not report[names[0]]["failed"]
    assert core.rehearsal_issue(report, names) == "key"


def test_reconcile_report_only_lists_paths_on_request():
    expected = {"u1/я", "u1/а", "u1/common"}
    available = {"u1/\udcfe", "u1/common"}
    counts = core.reconcile_report(expected, available, False)
    assert counts == {'expected': 3, 'available': 2, 'missing': 2, 'extra': 1}
    assert counts == {"expected": 3, "available": 2, "missing": 2, "extra": 1}
    assert core.reconcile_report(expected, available, True) == {
        **counts, "missing_paths": ["u1/а", "u1/я"], "extra_paths": ["u1/\udcfe"]}


def test_manage_commands_reject_unexpected_arguments_before_dispatch():
    for cmd in ("set-email", "recover-email", "create-admin", "backup", "migration-backup", "verify-backup"):
        assert core.manage_operation([cmd]) == cmd
    for cmd in ("rehearse-restore", "verify-backup", "rotate-data-key", "reconcile-media"):
        assert core.manage_operation([cmd, "\udcfe.db"]) == cmd
    for args in (["record-rehearsal", "ok"], ["record-rehearsal", "failed"],
                 ["rehearse-restore", "newest", "--record"], ["reconcile-media", "file", "--list"]):
        assert core.manage_operation(args) == args[0]
    for args in ([], ["unknown"], ["create-admin", "extra"], ["record-rehearsal", "done"],
                 ["rehearse-restore", "file", "--list"], ["reconcile-media", "file", "--record"],
                 ["verify-backup", "a", "b"], ["rotate-data-key"]):
        assert core.manage_operation(args) is None
