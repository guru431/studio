"""Эталон отчётов о копии и разбора команд хоста."""


def backup_report(names, full):
    counts = {name: {"ok": 0, "failed": 0} for name in names}
    if not full:
        return {"problems": [], **counts}
    return {"backup": None, "at": None, "size": None, "integrity": None, "schema_from": None, "schema_to": None,
            "users": None, **counts,
            "files": {"state": "skipped", "present": 0, "missing": 0, "mismatched": 0, "checked": 0, "total": 0},
            "ok": False, "skipped": False, "took": 0, "problems": []}


def backup_summary(out, names, notified, now):
    skipped = bool(out.get("skipped"))
    details = {}
    if "files" in out:
        details["database_ok"] = bool(out.get("schema_to") and not out.get("foreign_key_violations")
                                      and out.get("users") and not any(out.get(k, {}).get("failed") for k in names))
        details["files"] = {key: out["files"][key] for key in ("state", "checked", "total", "missing", "mismatched")}
    return {**details, "ok": bool(out["ok"]), "skipped": skipped, "problems": len(out["problems"]), "at": now,
            "backup_at": out.get("at"), "notified": bool(out["ok"] or skipped or notified)}


def rehearsal_issue(report, names):
    if any(report[name]["failed"] for name in names):
        return "key"
    if report.get("skipped") or report["problems"]:
        return "schema"
    return None


def reconcile_report(expected, available, list_paths):
    missing, extra = expected - available, available - expected
    result = {"expected": len(expected), "available": len(available), "missing": len(missing), "extra": len(extra)}
    if list_paths:
        result.update(missing_paths=sorted(missing), extra_paths=sorted(extra))
    return result


def manage_operation(argv):
    match argv:
        case ["set-email" | "recover-email" | "create-admin" | "backup" | "migration-backup" | "verify-backup"]:
            return argv[0]
        case ["verify-backup" | "rehearse-restore" | "rotate-data-key" | "reconcile-media", _]:
            return argv[0]
        case ["record-rehearsal", "ok" | "failed"] | ["rehearse-restore", _, "--record"] | ["reconcile-media", _, "--list"]:
            return argv[0]
    return None
