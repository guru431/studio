"""Login, email codes, invitations and recovery on the caller's connection."""


def login_failure_count(db, actor):
    return db.execute("SELECT count(*) FROM auth_attempts WHERE actor=?", (actor,)).fetchone()[0]


def login_mail_setting(db, uid):
    return db.execute("SELECT email_codes FROM users WHERE id=?", (uid,)).fetchone()


def mail_refund(db, key):
    db.execute("UPDATE email_limits SET count=count-1 WHERE key = ? AND count > 0", (key,))


def mail_invitation_rows(db):
    return db.execute("SELECT * FROM invitations ORDER BY created DESC, id")


def mail_cancel_invitations(db, now, uid):
    db.execute("UPDATE invitations SET revoked=?,token_hash=NULL WHERE invited_by=? AND accepted IS NULL AND "
               "revoked IS NULL", (now, uid))


def mail_set_notice(db, enabled, uid):
    db.execute("UPDATE users SET login_notice=? WHERE id=?", (enabled, uid))


def mail_recipient(db, uid):
    return db.execute("SELECT email FROM users WHERE id = ?", (uid,)).fetchone()


def mail_consume(db, digest):
    return db.execute("DELETE FROM email_tokens WHERE digest = ?", (digest,)).rowcount


def mail_consume_bridge(db, uid, digest):
    return db.execute("DELETE FROM email_tokens WHERE user_id = ? AND kind = 'bridge' AND EXISTS (SELECT 1 FROM "
               "email_tokens WHERE digest = ?)", (uid, digest)).rowcount


def mail_registered(db, email):
    return db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone()


def mail_display_link(db, admin, now, expires, digest, invite_id):
    return db.execute("UPDATE invitations SET invited_by=?,created=?,expires=?,token_hash=?,sent=1,manual=1 WHERE "
               "id=? AND accepted IS NULL AND revoked IS NULL", (admin, now, expires, digest, invite_id)).rowcount


def mail_active_invitation(db, digest, now):
    return db.execute("SELECT * FROM invitations WHERE token_hash=? AND accepted IS NULL AND revoked IS NULL AND "
               "sent=1 AND expires>?", (digest, now)).fetchone()


def mail_recovery_account(db, identity):
    return db.execute("SELECT id,email FROM users WHERE (login=? OR email=?) AND disabled=0 AND email IS NOT NULL "
               "AND ldap_guid IS NULL", (identity, identity)).fetchone()


def mail_current_address(db, uid, email):
    return db.execute("SELECT 1 FROM users WHERE id=? AND email=?", (uid, email)).fetchone()


def mail_notice_account(db, uid):
    return db.execute("SELECT email, timezone FROM users WHERE id=? AND disabled=0", (uid,)).fetchone()


def authenticator_record(db, uid):
    return db.execute("SELECT totp_secret FROM users WHERE id = ?", (uid,)).fetchone()


def authenticator_redeem(db, uid, digest):
    return db.execute("DELETE FROM totp_backup WHERE user_id = ? AND digest = ?", (uid, digest)).rowcount


def authenticator_remaining(db, uid):
    return db.execute("SELECT count(*) FROM totp_backup WHERE user_id = ?", (uid,)).fetchone()[0]


def authenticator_login(db, uid):
    return db.execute("SELECT login FROM users WHERE id = ?", (uid,)).fetchone()[0]


def authenticator_challenge(db, digest):
    return db.execute("SELECT 1 FROM email_tokens WHERE digest = ? AND kind = 'totp'", (digest,)).fetchone()
