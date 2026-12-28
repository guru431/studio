"""Уведомления активных сессий и сообщения о проверке копии."""
import hashlib
import json

from .reference_account_delivery import backup_alert, push_payload
from .reference_delivery_rules import delivery_languages
from .reference_notices import ntfy_settings, notice_muted
from .reference_notification_plans import reminder_intervals, push_subscription, ntfy_write, unread_scans_query


def notify_backup(db, key, clock, stale_after):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None and stale_after is not None:
        key = "backup_first_due"
        db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, json.dumps({"at": clock()})))
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    alert = backup_alert(row, clock(), stale_after)
    if alert is not None:
        admins = [r["id"] for r in db.execute("SELECT id FROM users WHERE is_admin = 1 AND disabled = 0")]
        if admins and db.execute("UPDATE settings SET value = ? WHERE key = ? AND value = ?",
                                 (alert[0], key, row["value"])).rowcount == 1:
            return admins, alert[1]


def notify_device(db, uid, digest, default_server):
    row = db.execute("SELECT server, topic, enabled, token_enc IS NOT NULL AS has_token"
                     " FROM ntfy_devices WHERE user_id = ? AND digest = ?", (uid, digest)).fetchone()
    old, suffix = None, ""
    if row is None:
        old = db.execute("SELECT server, topic, token_enc IS NOT NULL AS has_token FROM ntfy_settings"
                         " WHERE user_id = ?", (uid,)).fetchone()
        suffix = hashlib.sha256(digest.encode()).hexdigest()[:32]
    return ntfy_settings(row, old, default_server, suffix)


def notify_save(db, uid, digest, server, body, encrypt, language):
    old = db.execute("SELECT server, token_enc FROM ntfy_devices WHERE user_id = ? AND digest = ?",
                     (uid, digest)).fetchone()
    if old is None:
        old = db.execute("SELECT server, token_enc FROM ntfy_settings WHERE user_id = ?", (uid,)).fetchone()
    encrypted = encrypt(body.token) if body.token else None
    db.execute(*ntfy_write(uid, digest, server, body, old, encrypted, language))


def notify_language(db, digest, fallback):
    row = db.execute("SELECT lang FROM ntfy_devices WHERE digest = ? UNION ALL"
                     " SELECT lang FROM push_subs WHERE digest = ? LIMIT 1", (digest, digest)).fetchone()
    return row["lang"] if row else fallback


def notify_languages(db, digest):
    return delivery_languages(db.execute(
        "SELECT lang FROM ntfy_devices WHERE digest = ? UNION SELECT lang FROM push_subs WHERE digest = ?",
        (digest, digest)))


def notify_set_language(db, digest, lang):
    db.execute("UPDATE ntfy_devices SET lang = ? WHERE digest = ?", (lang, digest))
    db.execute("UPDATE push_subs SET lang = ? WHERE digest = ?", (lang, digest))


def notify_subscribe(db, uid, digest, endpoint, keys, now, lang):
    for query in push_subscription(uid, digest, endpoint, keys, now, lang):
        db.execute(*query)


def notify_subscribers(db, uid, now, skip):
    rows = db.execute("SELECT p.endpoint, p.p256dh, p.auth, p.digest, p.lang FROM push_subs p"
                      " JOIN sessions s ON s.digest = p.digest AND s.user_id = p.user_id"
                      " JOIN users u ON u.id = p.user_id"
                      " WHERE p.user_id = ? AND s.expires > ? AND u.disabled = 0", (uid, now))
    return [row for row in rows if row["digest"] not in skip]


def notify_payload(db, row, clock, content, fallback, href, tag):
    title, body = content
    payload = push_payload(title, body, row["lang"], fallback, href, tag)
    if db.execute("SELECT 1 FROM push_subs p JOIN sessions s ON s.digest = p.digest AND s.user_id = p.user_id"
                  " JOIN users u ON u.id = p.user_id WHERE p.endpoint = ? AND p.digest = ?"
                  " AND s.expires > ? AND u.disabled = 0", (row["endpoint"], row["digest"], clock())).fetchone():
        return payload


def notify_muted(db, uid, kind, now, local):
    rows = db.execute("SELECT n.digest, n.off, n.quiet_from, n.quiet_to, u.timezone FROM notify_prefs n"
                      " JOIN users u ON u.id = n.user_id WHERE n.user_id = ?", (uid,)).fetchall()
    return frozenset(notice_muted(rows, kind, now, local))


def notify_reminders(db, uid, default, now):
    rows = db.execute("SELECT s.digest, COALESCE(n.remind, ?) FROM sessions s LEFT JOIN notify_prefs n ON n.digest = s.digest"
                      " WHERE s.user_id = ? AND s.expires > ?", (default, uid, now))
    return reminder_intervals(rows)


def notify_unread(db, scan_ids):
    query = unread_scans_query(scan_ids)
    return {row[0] for row in db.execute(*query)} if query else set()
