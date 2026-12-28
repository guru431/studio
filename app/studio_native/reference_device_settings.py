"""Сессии, коды входа и настройки уведомлений устройства."""
from .reference_notices import notice_prefs, notice_values


def notify_preferences(db, user_id, digest, kinds, default):
    row = db.execute("SELECT off, quiet_from, quiet_to, remind FROM notify_prefs WHERE digest = ?",
                           (digest,)).fetchone()
    zone = db.execute("SELECT timezone FROM users WHERE id = ?", (user_id,)).fetchone()[0]
    return notice_prefs(row, zone, kinds, default)


def notify_save_preferences(db, digest, uid, body):
    db.execute(
        "INSERT INTO notify_prefs(digest, user_id, off, quiet_from, quiet_to, remind) VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(digest) DO UPDATE SET off = excluded.off, quiet_from = excluded.quiet_from,"
        " quiet_to = excluded.quiet_to, remind = excluded.remind",
        (digest, uid, *notice_values(body)))


def mail_code_setting(db, uid, enabled):
    db.execute("UPDATE users SET email_codes=? WHERE id=?", (int(enabled), uid))
    db.execute("DELETE FROM email_tokens WHERE user_id=? AND kind IN ('login','bridge')", (uid,))


def session_end(db, digest):
    rows = db.execute("DELETE FROM sessions WHERE digest = ? RETURNING user_id", (digest,)).fetchall()
    return rows[0]["user_id"] if rows else None


def session_device_kind(db, digest):
    row = db.execute("SELECT device, mobile FROM sessions WHERE digest = ?", (digest,)).fetchone()
    if row is None:
        return None
    return row["device"] or ("phone" if row["mobile"] else None)


def login_identity(db, value):
    row = db.execute("SELECT login FROM users WHERE login=? OR email=?", (value, value)).fetchone()
    return row[0] if row else value
