"""Проверка и ротация копий, сверка медиатеки и сводка службы."""
import fnmatch
from pathlib import PurePosixPath
import re

from .reference_account_delivery import service_summary
from .reference_backup_checks import backup_retired
from .reference_media_stream import media_thumbnail_path


def backup_catalog(registry):
    reads, writes = [], []
    for name, label, columns in registry:
        parts = []
        for table, column, *condition in columns:
            where = condition[0] if condition and condition[0] else f"{column} IS NOT NULL"
            parts.append(f"SELECT {column} FROM {table} WHERE {where}")
            writes.append(f"UPDATE {table} SET {column} = rotate_fernet({column}) WHERE {where}")
        reads.append((name, label, " UNION ALL ".join(parts)))
    return tuple(reads), tuple(writes)


def backup_selection(files, snapshots, published, migration):
    daily = [p for p in files if re.fullmatch(r"studio-\d{8}\.db", p.name)]
    migrations = [(match[1], p) for p in snapshots if (match := migration.fullmatch(p.name))]
    return backup_retired(daily, migrations, published)


def backup_listing(entries, pattern):
    names = sorted(e.name for e in entries if fnmatch.fnmatchcase(e.name, pattern))
    return len(names), names[-1] if names else None


def backup_complete(out, elapsed):
    out["ok"] = not out["problems"] and not out["skipped"]
    out["took"] = round(elapsed, 1)


def backup_status(out):
    return 0 if out["ok"] or out["skipped"] else 2 if out["backup"] is None else 1


def backup_media(rows):
    expected = set()
    for uid, mid, relative, thumb in rows:
        path = PurePosixPath(relative)
        if not path.parts or path.parts[0] != f"u{uid}" or ".." in path.parts or not re.fullmatch(r"[0-9a-f]{32}", mid):
            raise ValueError("invalid media path")
        expected.add(path.as_posix())
        if thumb:
            expected.add(media_thumbnail_path(path, mid).as_posix())
    return expected


def service_counters(now):
    return ("SELECT (SELECT count(*) FROM cleaner_deletions) AS total, (SELECT min(queued) FROM cleaner_deletions) AS oldest, "
            "(SELECT count(*) FROM project_members WHERE expires > ?1 AND expires <= ?2) + "
            "(SELECT count(*) FROM chat_project_members WHERE expires > ?1 AND expires <= ?2) AS expiring, "
            "COALESCE(SUM(CASE WHEN kind = 'login_fail' THEN count ELSE 0 END), 0) AS login, "
            "COALESCE(SUM(CASE WHEN kind = 'unlock_fail' AND detail = 'pin' THEN count ELSE 0 END), 0) AS pin, "
            "COALESCE(SUM(CASE WHEN kind = 'login_fail' AND u.ldap_guid IS NOT NULL THEN count ELSE 0 END), 0) AS ldap "
            "FROM security_events e JOIN users u ON u.id = e.user_id "
            "WHERE e.created >= ?3 AND kind IN ('login_fail', 'unlock_fail')", (now, now + 86400, now - 3600))


def service_dashboard(storage, worker, cli, row, rehearsal):
    cleaner = {k: row[k] for k in ("total", "oldest")}
    failures = {k: row[k] for k in ("login", "pin", "ldap")}
    return service_summary(storage, worker, cli, cleaner, row["expiring"], failures, rehearsal)


def admin_effects(was, body):
    password = body.password is not None
    if password and was is not None and was["ldap_guid"] is not None:
        raise ValueError("ldap_password")
    event = None
    if was is not None and body.is_admin is not None and bool(was["is_admin"]) != body.is_admin:
        event = "admin_grant" if body.is_admin else "admin_revoke"
    return bool(body.disabled or body.is_admin is False), bool(body.disabled or password), event
