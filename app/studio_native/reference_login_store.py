"""Атомарные части входа и повторной проверки пароля вокруг асинхронных проверок."""


def login_paused(db, key, now, period, maximum, bucket):
    db.execute("DELETE FROM auth_attempts WHERE created<=?", (now - period,))
    return db.execute("SELECT count(*) FROM auth_attempts WHERE bucket=?", (bucket(key),)).fetchone()[0] >= maximum


def _reserve(db, key, bucket, clock):
    return db.execute("INSERT INTO auth_attempts(bucket,actor,created) VALUES(?,?,?)",
                      (bucket(key), bucket(key[:2]), clock())).lastrowid


def login_prepare(db, name, keys, valid, bucket, clock):
    attempts = {key: _reserve(db, key, bucket, clock) for key in keys}
    row = None
    if valid:
        row = db.execute("SELECT id, pw_hash, ldap_guid FROM users WHERE login = ? AND disabled = 0", (name,)).fetchone()
    return attempts, row


def login_refund(db, attempts):
    for attempt in attempts:
        db.execute("DELETE FROM auth_attempts WHERE id=?", (attempt,))


def login_current(db, uid, stored):
    return db.execute("SELECT 1 FROM users WHERE id = ? AND pw_hash = ? AND disabled = 0",
                      (uid, stored)).fetchone() is not None


def login_success(db, row, updated, bucket, name, ip, attempts):
    uid, stored = row["id"], row["pw_hash"]
    if updated is not None and db.execute("UPDATE users SET pw_hash=? WHERE id=? AND pw_hash=? AND disabled=0",
                                          (updated, uid, stored)).rowcount:
        stored = updated
    if not login_current(db, uid, stored):
        return None
    db.execute("DELETE FROM auth_attempts WHERE bucket=?", (bucket(("pair", name, ip)),))
    if ("ip", ip) in attempts:
        login_refund(db, [attempts[("ip", ip)]])
    return uid


def login_confirm_prepare(db, uid, key, bucket, clock):
    attempt = _reserve(db, key, bucket, clock)
    row = db.execute("SELECT pw_hash, ldap_guid FROM users WHERE id = ? AND disabled=0", (uid,)).fetchone()
    return attempt, row


def login_confirm_finish(db, uid, digest, attempt, now, key, bucket):
    if db.execute("SELECT 1 FROM sessions WHERE digest = ? AND user_id = ? AND expires > ?",
                  (digest, uid, now)).fetchone() is None:
        login_refund(db, [attempt])
        return False
    db.execute("DELETE FROM auth_attempts WHERE bucket=?", (bucket(key),))
    return True
