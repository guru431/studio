"""Работа с сессиями на одном соединении. Часы и случайные значения задаёт сервер."""
from .reference_login_forms import session_change, session_create, session_drop
from .reference_login_records import event_match, event_writes
from .reference_session_state import challenges_forget, session_view


def session_start(db, uid, digest, csrf, now, lifetime, device):
    for query in session_create(uid, digest, csrf, now, lifetime, device):
        db.execute(*query)
    db.execute("UPDATE users SET last_activity = ? WHERE id = ?"
               " AND (last_activity IS NULL OR last_activity < ?)", (now, uid, now))


def session_load(db, key, clock, renew, limits, user):
    row = db.execute(
        "SELECT u.id, u.login, u.name, u.is_admin, u.theme, u.default_connection_id, u.default_model,"
        " u.disabled, u.screen_lock, u.screen_lock_timeout, s.csrf, s.expires, s.renewed, s.seen"
        " FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.digest = ?", (key,)).fetchone()
    if row is None:
        return None
    now = clock()
    age, grace, lifetime = limits
    session = session_view(row, now, renew, age, grace, user)
    if change := session_change(session, key, now, lifetime):
        db.execute(*change)
    return session


def session_remove(db, user_id, keep):
    return [row["digest"] for row in db.execute(*session_drop(user_id, keep))]


def session_forget(uid, digests, close, forget, challenges):
    for digest in digests:
        close(uid, digest, close_computers=True)
        forget(uid, digest)
    challenges_forget(challenges, set(digests))


def session_remember(db, digest, user_agent, address, device):
    from .reference import session_device
    browser, os, model = session_device(user_agent)
    db.execute(
        "UPDATE sessions SET browser = COALESCE(?, browser), os = COALESCE(?, os),"
        " model = COALESCE(?, model), ip = COALESCE(?, ip), device = COALESCE(?, device) WHERE digest = ? AND"
        " (browser IS NOT COALESCE(?, browser) OR os IS NOT COALESCE(?, os)"
        " OR model IS NOT COALESCE(?, model) OR ip IS NOT COALESCE(?, ip) OR device IS NOT COALESCE(?, device))",
        (browser, os, model, address, device, digest, browser, os, model, address, device))


def session_event(db, uid, kind, fields, now, noisy, limits):
    detail, device, session, ip = fields
    detail, match = event_match(uid, kind, detail, session, ip, now, limits[:2], noisy)
    previous = db.execute(*match).fetchone() if match else None
    for query in event_writes(uid, kind, (detail, device, session, ip), now, previous, noisy, limits[2:]):
        db.execute(*query)
