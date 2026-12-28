"""Управление сеансами, профилем и связанной историей учётки."""
from .reference_account_changes import emergency_deletions, history_deletions
from .reference_account_view import profile_defaults, profile_views
from .reference_delivery_rules import session_cards
from .reference_record_pages import section_update
from .reference_session_store import session_remove
import json


def account_session_list(db, uid, now, current, handle):
    rows = db.execute(
        "SELECT s.digest, s.created, COALESCE(s.active, s.seen) AS active, s.device, s.mobile,"
        " s.browser, s.os, s.model, s.label, s.ip,"
        " EXISTS (SELECT 1 FROM push_subs p WHERE p.digest = s.digest) AS push,"
        " EXISTS (SELECT 1 FROM ntfy_devices n WHERE n.digest = s.digest AND n.enabled = 1) AS ntfy"
        " FROM sessions s WHERE s.user_id = ? AND s.expires > ?", (uid, now)).fetchall()
    return {"items": session_cards(rows, current, handle)}


def account_session_key(db, uid, now, sid, handle):
    for row in db.execute("SELECT digest FROM sessions WHERE user_id = ? AND expires > ?", (uid, now)):
        if handle(row["digest"]) == sid:
            return row["digest"]


def account_emergency(db, uid, agents):
    for query in emergency_deletions(uid):
        db.execute(*query)
    digests = session_remove(db, uid, None)
    db.execute("DELETE FROM chat_shares WHERE agent_id IN (SELECT id FROM agents WHERE user_id = ?)", (uid,))
    db.execute("UPDATE users SET password_reset = NULL WHERE id = ?", (uid,))
    revoked = db.execute("DELETE FROM agents WHERE user_id = ? RETURNING id, name", (uid,)).fetchall() if agents else []
    return digests, revoked


def account_change_password(db, uid, pw_hash, confirmed, keep):
    if db.execute("UPDATE users SET pw_hash = ? WHERE id = ? AND pw_hash = ? AND disabled = 0",
                  (pw_hash, uid, confirmed)).rowcount:
        return session_remove(db, uid, keep)


def account_save_profile(db, uid, changes, views, order, choices, engines):
    if views is not None:
        stored = db.execute("SELECT views FROM users WHERE id = ?", (uid,)).fetchone()["views"]
        changes["views"] = json.dumps(profile_views(stored, views, order))
    if choices is not None:
        stored = db.execute("SELECT code_defaults FROM users WHERE id = ?", (uid,)).fetchone()[0]
        merged = profile_defaults(stored, choices, engines)
        if merged is None:
            return False
        changes["code_defaults"] = json.dumps(merged)
    if changes:
        db.execute(*section_update("users", changes, uid, None))
    return True


def account_clear_history(db, uid, queue, preserve):
    queue(uid, db.execute("SELECT id, rel_path FROM media WHERE user_id = ?", (uid,)))
    before, after = history_deletions(uid)
    for query in before:
        db.execute(*query)
    preserve(uid)
    for query in after:
        db.execute(*query)
