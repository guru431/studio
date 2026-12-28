"""Подготовка приглашения и условная публикация ссылки после повторной проверки прав."""


def invite_prepare(db, body, admin, new_token, clock, new_id, lifetime):
    old = db.execute("SELECT * FROM invitations WHERE email=?", (body.email,)).fetchone()
    if old and old["accepted"] is not None:
        db.execute("UPDATE invitations SET accepted=NULL,user_id=NULL,token_hash=NULL,revoked=NULL,sent=0"
                   " WHERE id=?", (old["id"],))
        old = db.execute("SELECT * FROM invitations WHERE id=?", (old["id"],)).fetchone()
    token, now = new_token(), clock()
    iid = old["id"] if old else new_id(12)
    if not old:
        db.execute("INSERT INTO invitations(id,email,comment,is_admin,invited_by,created,expires) VALUES (?,?,?,?,?,?,?)",
                   (iid, body.email, body.comment, int(body.is_admin), admin, now, now + lifetime))
    return token, (iid, now, old["token_hash"] if old else None, old["revoked"] if old else None)


def invite_publish(db, body, admin, previous, digest, manual, lifetime):
    iid, now, prior, revoked = previous
    changed = db.execute("UPDATE invitations SET comment=?,is_admin=?,invited_by=?,created=?,expires=?,"
                         "token_hash=?,revoked=NULL,sent=1,manual=? WHERE id=? AND accepted IS NULL"
                         " AND token_hash IS ? AND revoked IS ?",
                         (body.comment, int(body.is_admin), admin, now, now + lifetime,
                          digest, int(manual), iid, prior, revoked)).rowcount
    if changed:
        return db.execute("SELECT * FROM invitations WHERE id=?", (iid,)).fetchone()


def invite_revoke(db, iid, now):
    if db.execute("UPDATE invitations SET revoked=?,token_hash=NULL WHERE id=? AND accepted IS NULL"
                  " AND revoked IS NULL AND sent=1 AND expires>?", (now, iid, now)).rowcount:
        return True
    return bool(db.execute("DELETE FROM invitations WHERE id=? AND (accepted IS NULL OR user_id IS NULL)",
                           (iid,)).rowcount)


def invite_comment(db, iid, comment):
    if db.execute("UPDATE invitations SET comment=? WHERE id=?", (comment, iid)).rowcount:
        return db.execute("SELECT * FROM invitations WHERE id=?", (iid,)).fetchone()


def mail_issue(db, uid, kind, email, timing, create, target):
    now, seconds = timing
    db.execute("DELETE FROM email_tokens WHERE expires <= ?", (now,))
    row = db.execute("SELECT pw_hash FROM users WHERE id = ? AND disabled=0", (uid,)).fetchone()
    if row is None:
        return None
    token, digest, stamp, secret_hash = create(row["pw_hash"])
    db.execute("INSERT INTO email_tokens(digest,kind,user_id,email,password_stamp,secret_hash,next,created,expires)"
               " VALUES (?,?,?,?,?,?,?,?,?)", (digest, kind, uid, email, stamp, secret_hash, target(), now, now + seconds))
    return token
