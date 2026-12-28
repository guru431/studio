"""Изменения ролей и идентификаторов LDAP на открытой базе."""
from .reference_maintenance import admin_effects
from .reference_record_pages import section_update
from .reference_session_store import session_remove


def _end_access(db, uid):
    digests = session_remove(db, uid, None)
    db.execute("DELETE FROM email_tokens WHERE user_id=?", (uid,))
    return digests


def admin_bind_ldap(db, uid, guid, stamp):
    if db.execute("UPDATE users SET ldap_guid=?, pw_hash=?, password_reset=NULL"
                  " WHERE id=? AND ldap_guid IS NULL", (guid, stamp, uid)).rowcount:
        return _end_access(db, uid)


def admin_user_change(db, uid, body, changes, keep_admin, record, revoke_invitations):
    was = db.execute("SELECT is_admin, ldap_guid FROM users WHERE id = ?", (uid,)).fetchone()
    try:
        revoke, end, event = admin_effects(was, body)
    except ValueError:
        return None
    if revoke:
        keep_admin(uid)
    if changes:
        db.execute(*section_update("users", changes, uid, None))
    if event:
        record(uid, event)
    digests = session_remove(db, uid, None) if end else []
    if revoke:
        revoke_invitations(uid)
    return digests


def admin_revoke_ldap(db, rows, saved, enter, barrier, revoke_invitations, record):
    revoked = []
    if saved is not None:
        db.execute("INSERT INTO settings(key,value) VALUES('ldap',?)"
                   " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (saved,))
    for uid, guid in rows:
        changed = db.execute("UPDATE users SET disabled=1 WHERE id=? AND ldap_guid=? AND disabled=0",
                             (uid, guid)).rowcount
        if changed:
            enter(barrier(uid))
            digests = _end_access(db, uid)
            revoke_invitations(uid)
            record(uid, "ldap_revoke")
            revoked.append((uid, digests))
    return revoked


def account_revoke_links(db, uid, count_files):
    shares = db.execute("DELETE FROM chat_shares WHERE user_id = ? OR agent_id IN"
                        " (SELECT id FROM agents WHERE user_id = ?)", (uid, uid)).rowcount
    files = count_files(uid)
    db.execute("DELETE FROM file_links WHERE user_id = ?", (uid,))
    db.execute("DELETE FROM project_links WHERE user_id = ?", (uid,))
    return shares, files
