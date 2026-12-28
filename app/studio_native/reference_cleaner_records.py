"""Маршрутизация вложений, восстановление после отката и ручные контексты Cleaner."""
from .reference_cleaner_context import cleaner_stalls, cleaner_manual_rollback, cleaner_context_writes
from .reference_cleaner_data import cleaner_manual_status


def cleaner_recover_keys(db, script):
    count = db.execute("SELECT count(*) FROM cleaner_rollback").fetchone()[0]
    if count:
        db.executescript(script)
    return count


def cleaner_recover_policy(db, row, key, saved, settings, policy):
    if row is not None and not saved(row):
        config = settings()
        if not config["reenter"]:
            db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, policy(row["value"], config)))


def cleaner_private_upload(db, attachment, routed):
    row = db.execute(
        "SELECT a.user_id, a.cleaner_used, c.connection_id FROM attachments a LEFT JOIN messages m ON m.id = a.message_id"
        " LEFT JOIN chats c ON c.id = m.chat_id WHERE a.id = ?", (attachment,)).fetchone()
    return row is not None and (bool(row["cleaner_used"]) or routed(row["user_id"], row["connection_id"]))


def cleaner_public_endpoint(address, allowed, url, ip):
    if not allowed(address):
        return True
    try:
        return ip(url(address).host).is_global
    except ValueError:
        return True


def cleaner_speech_blocked(uid, dialog, conn, routed, chat, checks):
    connection, external, via = checks
    if chat is not None:
        dialog = connection(uid, chat)
    return external(conn) and (routed or via(uid, dialog))


def cleaner_stalled_by_owner(db, uid, now):
    rows = db.execute("SELECT base_url, COUNT(*) AS n FROM cleaner_deletions WHERE user_id = ? AND retry_at > ?"
                      " GROUP BY base_url ORDER BY base_url", (uid, now))
    return cleaner_stalls(rows)


def cleaner_manual_info(legacy, address, allowed):
    return cleaner_manual_status(address, bool(address) and allowed(address), legacy["base_url"] if legacy else None)


def cleaner_begin_manual(db, id, uid, connection, credentials, created):
    for query in cleaner_context_writes(("manual", id, connection), id, uid, id, credentials, created, (False, False)):
        db.execute(*query)


def cleaner_cancel_manual(db, id, uid, address, encrypted, created):
    for query in cleaner_manual_rollback(id, uid, address, encrypted, created):
        db.execute(*query)


def cleaner_configuration(db, policy, settings):
    return db.execute(
        "SELECT value, (SELECT value FROM settings WHERE key = ?) AS policy FROM settings WHERE key = ?",
        (policy, settings)).fetchone()


def cleaner_chat_connection(db, chat, uid):
    return db.execute(
        "SELECT connection_id FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid)).fetchone()


def cleaner_forget_route(db, resource, item, connection):
    db.execute(
        "DELETE FROM cleaner_contexts WHERE resource = ? AND item_id = ? AND connection_id = ? AND id "
        "IN (SELECT id FROM cleaner_route_contexts)",
        (resource, item, connection))


def cleaner_manual_active(db, uid):
    return db.execute("SELECT * FROM cleaner_manual_access WHERE user_id = ? AND active = 1", (uid,)).fetchone()


def cleaner_manual_context(db, uid, chat):
    return db.execute(
        "SELECT * FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ? AND id = ?",
        (uid, chat)).fetchone()


def cleaner_manual_delete(db, chat, uid):
    db.execute(
        "DELETE FROM cleaner_contexts WHERE resource = 'manual' AND id = ? AND user_id = ?",
        (chat, uid))
