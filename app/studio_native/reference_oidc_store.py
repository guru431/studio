"""Привязка одноразовых выдач Cleaner к действующей сессии Studio."""
from .reference_login_forms import oidc_issue_code, oidc_token_write, oidc_redeem

_SOURCE = (
    "SELECT u.login, o.subject, s.expires FROM sessions s"
    " JOIN users u ON u.id = s.user_id JOIN cleaner_oidc_subjects o ON o.user_id = u.id"
    " WHERE s.digest = ? AND s.expires > ? AND u.disabled = 0 AND u.email != ''"
)


def oidc_session(db, digest, cutoff, locked):
    source = db.execute(_SOURCE, (digest, cutoff)).fetchone()
    if source is not None and not locked(digest, "cleaner"):
        return source


def oidc_store_grant(db, token, session, binding, source, now, lifetime):
    db.execute("DELETE FROM cleaner_oidc_tokens WHERE expires <= ?", (now,))
    db.execute(*oidc_token_write(token, session, binding, source, now, lifetime, False))


def oidc_store_code(db, digest, session, binding, flow, now, lifetime):
    for query in oidc_issue_code(digest, session, binding, flow, now, lifetime):
        db.execute(*query)


def oidc_code_owner(db, digest, binding, now, challenge, compare, locked):
    row = db.execute("SELECT * FROM cleaner_oidc_codes WHERE digest = ? AND client_binding = ? AND expires > ?",
                     (digest, binding, now)).fetchone()
    if row is None or not compare(challenge, row["challenge"]):
        return None
    source = oidc_session(db, row["session_digest"], now + 1, locked)
    if source is not None:
        db.execute("DELETE FROM cleaner_oidc_codes WHERE digest = ?", (digest,))
        db.execute("DELETE FROM cleaner_oidc_tokens WHERE expires <= ?", (now,))
        return row, source


def oidc_store_access(db, token, session, binding, source, now, lifetime):
    age = min(lifetime, int(source["expires"] - now))
    db.execute("INSERT INTO cleaner_oidc_tokens(digest, session_digest, client_binding, expires) VALUES(?, ?, ?, ?)",
               (token, session, binding, now + age))
    return age


def oidc_token_subject(db, digest, binding, now, locked):
    entry = db.execute("SELECT session_digest, client_binding FROM cleaner_oidc_tokens "
                       "WHERE digest = ? AND client_binding IN (?, ?) AND expires > ?",
                       (digest, binding, "workspace:" + binding, now)).fetchone()
    if entry is not None:
        source = oidc_session(db, entry["session_digest"], now, locked)
        if source is not None:
            return {"sub": source["subject"]}


def oidc_grant_owner(db, digest, binding, now, workspace, locked):
    entry = db.execute(*oidc_redeem(digest, binding, now)).fetchone()
    if entry is not None:
        session = entry["session_digest"]
        source = oidc_session(db, session, now + 1 if workspace else now, locked)
        if source is not None:
            return session, source
