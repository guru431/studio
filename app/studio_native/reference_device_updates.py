"""Session locks, PIN compare-and-swap and device notifications."""


def screen_session(db, digest):
    return db.execute("SELECT u.screen_lock, u.screen_lock_sections, u.screen_lock_timeout, u.disabled, s.seen, "
               "s.expires, s.user_id FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = "
               "?", (digest,)).fetchone()


def notify_disconnect(db, uid, digest):
    db.execute("DELETE FROM ntfy_devices WHERE user_id = ? AND digest = ?", (uid, digest))


def notify_live_session(db, digest, uid, now):
    return db.execute("SELECT 1 FROM sessions WHERE digest = ? AND user_id = ? AND expires > "
               "?", (digest, uid, now)).fetchone()


def notify_unsubscribe(db, digest):
    return db.execute("DELETE FROM push_subs WHERE digest = ?", (digest,)).rowcount


def notify_clear_subscriptions(db):
    db.execute("DELETE FROM push_subs")


def notify_expire_endpoint(db, endpoint):
    db.execute("DELETE FROM push_subs WHERE endpoint = ?", (endpoint,))


def notify_endpoint(db, digest):
    return db.execute("SELECT endpoint FROM push_subs WHERE digest = ?", (digest,)).fetchone()


def notify_live_chat(db, chat_id):
    return db.execute("SELECT 1 FROM chats WHERE id = ? AND deleted IS NULL", (chat_id,)).fetchone()


def account_timezone(db, uid):
    return db.execute("SELECT timezone FROM users WHERE id = ?", (uid,)).fetchone()[0]


def screen_seen(db, value, digest):
    db.execute("UPDATE sessions SET seen = ?, active = COALESCE(?, active) WHERE digest = "
               "?", (value, value, digest))


def screen_clear_presence(db, digest):
    db.execute("UPDATE sessions SET present = NULL WHERE digest = ?", (digest,))


def screen_reset_failures(db, uid):
    db.execute("UPDATE users SET pin_fails = 0 WHERE id = ?", (uid,))


def screen_mobile(db, digest):
    db.execute("UPDATE sessions SET mobile = 1 WHERE digest = ?", (digest,))


def screen_delete_pin(db, uid):
    return db.execute("UPDATE users SET pin_hash = NULL WHERE id = ? AND pin_hash IS NOT "
               "NULL", (uid,)).rowcount


def screen_set_pin(db, hash, uid, confirmed):
    return db.execute("UPDATE users SET pin_hash=? WHERE id=? AND pw_hash=? AND disabled=0", (hash, uid, confirmed)).rowcount


def screen_upgrade_pin(db, hash, uid, stored):
    return db.execute("UPDATE users SET pin_fails=0, pin_hash=? WHERE id=? AND pin_hash=? AND "
               "disabled=0", (hash, uid, stored)).rowcount
