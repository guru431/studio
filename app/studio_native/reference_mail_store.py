"""Попытки, приглашения, подтверждение почты, восстановление и второй фактор."""
from .reference_login_records import mail_token_valid, mail_limit, login_notice_query
from .reference_session_store import session_remove


def mail_reserve(db, now, last, key, cost, seconds, maximum):
    prune, reserve = mail_limit(now, last, key, cost, seconds, maximum)
    if prune:
        db.execute(*prune)
        last = now
    return last, bool(db.execute(*reserve).rowcount)


def mail_token_record(db, key, kind, clock, attempts, digest):
    row = db.execute("SELECT t.*, u.pw_hash, u.ldap_guid, u.email AS current_email FROM email_tokens t"
                     " JOIN users u ON u.id=t.user_id WHERE t.digest=? AND t.kind=? AND u.disabled=0",
                     (key, kind)).fetchone()
    if mail_token_valid(row, kind, clock, attempts, digest):
        return row


def mail_bridge_record(db, uid, clock, attempts, digest):
    row = db.execute("SELECT t.*,u.pw_hash,u.email AS current_email FROM email_tokens t JOIN users u ON u.id=t.user_id"
                     " WHERE t.user_id=? AND t.kind='bridge' AND u.disabled=0 ORDER BY t.created DESC,t.rowid DESC LIMIT 1",
                     (uid,)).fetchone()
    if mail_token_valid(row, "bridge", clock, attempts, digest):
        return row


def mail_code_attempt(db, digest, attempts, now):
    row = db.execute("UPDATE email_tokens SET attempts = attempts + 1"
                     " WHERE digest = ? AND attempts < ? AND expires > ? RETURNING attempts",
                     (digest, attempts, now)).fetchone()
    if row is not None:
        return attempts - row["attempts"]


def mail_invite_accept(db, row, uid, login, hashed, clock, theme):
    created = db.execute("INSERT INTO users(id,login,name,pw_hash,is_admin,created,email,theme)"
                         " VALUES (?,?,?,?,?,?,?,?)",
                         (uid, login, login, hashed, row["is_admin"], clock(), row["email"], theme)).lastrowid
    db.execute("UPDATE invitations SET accepted=?,user_id=?,token_hash=NULL WHERE id=?",
               (clock(), created, row["id"]))
    return created


def mail_recover(db, row, now, hashed):
    if not db.execute("DELETE FROM email_tokens WHERE digest = ? AND expires > ?", (row["digest"], now)).rowcount:
        return None
    uid = row["user_id"]
    db.execute("UPDATE users SET pw_hash=? WHERE id=?", (hashed, uid))
    digests = session_remove(db, uid, None)
    db.execute("DELETE FROM email_tokens WHERE user_id=?", (uid,))
    return digests


def mail_change(db, uid, email, keep):
    db.execute("UPDATE users SET email=? WHERE id=?", (email, uid))
    db.execute("DELETE FROM email_tokens WHERE user_id=?", (uid,))
    return session_remove(db, uid, keep)


def mail_notice_due(db, uid, device, browser, ip, configured, since):
    row = db.execute("SELECT login_notice, email FROM users WHERE id=?", (uid,)).fetchone()
    if row is None or not row["login_notice"] or not row["email"] or not configured():
        return False
    return bool(db.execute(*login_notice_query(uid, device, browser, ip, since())).fetchone()[0])


def authenticator_clear(db, uid):
    db.execute("UPDATE users SET totp_secret = NULL, totp_step = 0 WHERE id = ?", (uid,))
    db.execute("DELETE FROM totp_backup WHERE user_id = ?", (uid,))
    db.execute("DELETE FROM email_tokens WHERE user_id = ? AND kind = 'totp'", (uid,))


def authenticator_enable(db, uid, encrypted, step, digests):
    authenticator_clear(db, uid)
    db.execute("UPDATE users SET totp_secret = ?, totp_step = ? WHERE id = ?", (encrypted, step, uid))
    db.executemany("INSERT INTO totp_backup(user_id, digest) VALUES (?, ?)", [(uid, digest) for digest in digests])
    db.execute("DELETE FROM email_tokens WHERE user_id = ? AND kind IN ('login', 'bridge')", (uid,))


def authenticator_advance(db, uid, secret, code, clock, matching):
    last = db.execute("SELECT totp_step FROM users WHERE id = ?", (uid,)).fetchone()[0]
    step = matching(secret, code, clock(), last)
    return step is not None and db.execute(
        "UPDATE users SET totp_step = ? WHERE id = ? AND totp_step < ?", (step, uid, step)).rowcount == 1
