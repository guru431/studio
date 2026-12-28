"""Время активности, попытки PIN, ключи и связанные блокировки."""
import json

from .reference_history_queries import lock_expired
from .reference_record_access import media_scope_query, section_protected, stream_session
from .reference_record_visibility import scan_origins, scope_scans
from .reference_screen import shared_media_scope
from .reference_session_state import screen_state


def screen_snapshot(db, uid, digest, session, clock, section, params):
    grace, csrf, limit = params
    row = db.execute("SELECT pin_hash IS NOT NULL AS pin, pin_fails FROM users WHERE id = ?", (uid,)).fetchone()
    policy = session(digest)
    if policy is None or row is None:
        return None
    locked = lock_expired(policy, clock(), grace) and section_protected(policy, section)
    keys = db.execute("SELECT 1 FROM passkeys WHERE user_id = ? LIMIT 1", (uid,)).fetchone() is not None
    return screen_state(row, policy, json.loads(policy["screen_lock_sections"]), locked, keys, csrf, limit)


def screen_alive(db, uid, digest, now, row, body, grace):
    expired = lock_expired(row, now, grace)
    locked = expired and section_protected(row, body.section)
    if not expired and body.active:
        db.execute("UPDATE sessions SET seen = ?, active = COALESCE(?, active) WHERE digest = ?", (now, now, digest))
    if not locked:
        db.execute("UPDATE sessions SET present = ? WHERE digest = ?", (now, digest))
        if body.interacted:
            db.execute("UPDATE users SET last_activity = ? WHERE id = ?"
                       " AND (last_activity IS NULL OR last_activity < ?)", (now, uid, now))
    return {"locked": locked, "expired": expired}


def screen_change(db, uid, current, body):
    sections = body.sections if body.sections is not None else json.loads(current["screen_lock_sections"])
    timeout = body.timeout if body.timeout is not None else current["screen_lock_timeout"]
    db.execute("UPDATE users SET screen_lock = ?, screen_lock_sections = ?, screen_lock_timeout = ? WHERE id = ?",
               (int(body.enabled), json.dumps(sections), timeout, uid))
    event = None
    if body.enabled != bool(current["screen_lock"]):
        event = "screen_lock_on" if body.enabled else "screen_lock_off"
    elif body.enabled and (sections != json.loads(current["screen_lock_sections"])
                           or timeout != current["screen_lock_timeout"]):
        event = "screen_lock_change"
    return {"screen_lock": body.enabled, "screen_lock_sections": sections, "screen_lock_timeout": timeout}, event


def screen_pin_attempt(db, uid, maximum):
    rows = db.execute("UPDATE users SET pin_fails = pin_fails + 1"
                      " WHERE id = ? AND pin_hash IS NOT NULL AND pin_fails < ?"
                      " RETURNING pin_fails, pin_hash", (uid, maximum)).fetchall()
    if rows:
        return rows[0]["pin_fails"], rows[0]["pin_hash"]
    row = db.execute("SELECT pin_hash FROM users WHERE id = ?", (uid,)).fetchone()
    return (None, None) if row is None or row["pin_hash"] is None else (maximum, None)


def screen_descriptors(db, uid, rp, descriptor, decode, transport):
    rows = db.execute("SELECT id, transports FROM passkeys WHERE user_id = ?"
                      " AND (? IS NULL OR login_rp_id = ?) ORDER BY created", (uid, rp, rp))
    return [descriptor(id=decode(r["id"]), transports=[transport(t) for t in json.loads(r["transports"])])
            for r in rows]


def screen_passkeys(db, uid, handle):
    rows = db.execute("SELECT id, name, created, used, login_rp_id FROM passkeys WHERE user_id = ? ORDER BY created DESC",
                      (uid,))
    return {"items": [{"id": handle(r["id"]), "name": r["name"], "created": r["created"], "used": r["used"],
                       "sign_in_host": r["login_rp_id"]} for r in rows]}


def screen_remove_key(db, uid, key_id, handle):
    rows = db.execute("SELECT id FROM passkeys WHERE user_id = ?", (uid,)).fetchall()
    found = next((r["id"] for r in rows if handle(r["id"]) == key_id), None)
    if found is None:
        return False
    db.execute("DELETE FROM passkeys WHERE id = ? AND user_id = ?", (found, uid))
    return True


def screen_media_sections(db, uid, media_id, sources):
    found = {row[0] for row in db.execute(*media_scope_query(uid, media_id, sources))}
    shares = db.execute("SELECT s.chat_id, s.item_kind, s.item_id FROM chat_share_files f"
                        " JOIN chat_shares s ON s.id = f.share_id WHERE s.user_id = ? AND f.media_id = ?",
                        (uid, media_id)).fetchall()
    related, scans = shared_media_scope(shares, sources)
    origins = scan_origins(db.execute(*scope_scans(uid, media_id, scans)))
    return found | related | origins


def screen_stream(db, row, uid, now, grace, sections, chat_id):
    if not stream_session(row, uid, now, grace, sections):
        return False
    return chat_id is None or db.execute(
        "SELECT 1 FROM chats WHERE id=? AND user_id=? AND protected_used=0 AND deleted IS NULL",
        (chat_id, uid)).fetchone() is not None


def screen_unlock(db, uid, digest, now):
    db.execute("UPDATE sessions SET seen = ?, active = COALESCE(?, active) WHERE digest = ?", (now, now, digest))
    db.execute("UPDATE sessions SET present = ? WHERE digest = ?", (now, digest))
    db.execute("UPDATE users SET last_activity = ? WHERE id = ?"
               " AND (last_activity IS NULL OR last_activity < ?)", (now, uid, now))
