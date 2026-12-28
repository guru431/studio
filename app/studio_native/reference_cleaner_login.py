"""Обмен кода Cleaner на токен внутри одной транзакции."""
import base64
import hashlib

from .reference_oidc_store import oidc_code_owner, oidc_session, oidc_store_access, oidc_store_grant


def cleaner_authorize(cookie, resumed, silent, session_user, has_email, digest, locked):
    session = session_user(cookie, renew=False)
    if session is None:
        return None, "login_required" if resumed or silent else "login"
    if not has_email(session[0].id):
        return None, "interaction_required"
    key = digest(cookie)
    if locked(key, "cleaner"):
        return None, "interaction_required" if silent else "unlock"
    return key, None


def cleaner_grant(db, session, now, age, prefix, scope, callbacks):
    locked, generate, digest, binding = callbacks
    source = oidc_session(db, session, now + 1, locked)
    if source is None:
        return None
    token = prefix + generate()
    oidc_store_grant(db, digest(token), session, scope + binding(), source, now, age)
    return token


def cleaner_exchange(db, code, verifier, now, age, cfg, callbacks):
    digest, client_binding, compare, locked, generate, sign = callbacks
    db.execute("BEGIN IMMEDIATE")
    try:
        key = digest(code)
        client = client_binding(cfg)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode()
        owner = oidc_code_owner(db, key, client, now, challenge, compare, locked)
        if owner is None:
            return None
        row, source = owner
        access = generate()
        lifetime = oidc_store_access(db, digest(access), row["session_digest"], client, source, now, age)
        token = sign(cfg, source, row["nonce"], access, int(now))
        result = {"token_type": "Bearer", "access_token": access, "expires_in": lifetime, "id_token": token}
        db.execute("COMMIT")
        return result
    finally:
        if db.in_transaction:
            db.execute("ROLLBACK")
