"""Проверка и ротация только на переданной копии SQLite."""
import sqlite3
import stat

from .reference_backup_checks import (
    backup_integrity, backup_schema, backup_relations, backup_secrets, backup_file,
)


def backup_prepare(db, out, current, migrate):
    try:
        verdict = [row[0] for row in db.execute("PRAGMA integrity_check")]
    except sqlite3.DatabaseError:
        verdict = []
    if not backup_integrity(out, verdict):
        return False
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not backup_schema(out, version, current):
        return False
    try:
        migrate(db)
    except sqlite3.Error:
        out["problems"].append("шаги схемы к копии не применились")
        return False
    version = db.execute("PRAGMA user_version").fetchone()[0]
    users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    backup_relations(out, version, db.execute("PRAGMA foreign_key_check"), users)
    return True


def backup_check_fields(db, out, fields, readable):
    for name, words, sql in fields:
        backup_secrets(out, name, words, (readable(blob) for (blob,) in db.execute(sql)))


def backup_check_files(db, out, folder, clock, budget):
    files = out["files"]
    rows = db.execute("SELECT rel_path, size FROM media").fetchall()
    files["total"] = len(rows)
    try:
        folder.stat()
    except OSError:
        files["state"] = "down"
        out["problems"].append("шара недоступна: файлы не проверены")
        return
    start = clock()
    for rel, expected_size in rows:
        if clock() - start > budget:
            files["state"] = "partial"
            return
        try:
            info = (folder / rel).stat()
            backup_file(files, expected_size, info.st_size, stat.S_ISREG(info.st_mode))
        except FileNotFoundError:
            backup_file(files, expected_size, None, False)
        except OSError:
            files["state"] = "down"
            out["problems"].append("шара перестала отвечать: файлы проверены не все")
            return
    files["state"] = "ok"


def backup_rotate_fields(db, current, prefix, updates, stamp):
    if db.execute("PRAGMA user_version").fetchone()[0] != current:
        raise ValueError("rotation requires the current schema")
    stored = db.execute("SELECT id, secret_enc FROM mcp_servers").fetchall()
    pattern = prefix + "*"
    aliases = dict(db.execute("SELECT key, value FROM settings WHERE key GLOB ?", (pattern,)).fetchall())
    db.execute("DELETE FROM settings WHERE key GLOB ?", (pattern,))
    for statement in updates:
        db.execute(statement)
    after = dict(db.execute("SELECT id, secret_enc FROM mcp_servers").fetchall())
    for sid, old_secret in stored:
        old_stamp = stamp(old_secret)
        new_stamp = stamp(after[sid])
        original = aliases.get(prefix + old_stamp, old_stamp)
        db.execute("INSERT INTO settings(key, value) VALUES(?, ?)", (prefix + new_stamp, original))
