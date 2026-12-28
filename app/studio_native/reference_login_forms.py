"""Формы входа и обмена кодов Cleaner, выпуск сессий и одноразовые разрешения."""
import json
from urllib.parse import parse_qs

from .reference_http_views import page_field
from .reference_oidc_fields import oidc_grant, oidc_ticket


def login_fields(body):
    form = parse_qs(body.decode("utf-8", "replace"))
    typed = (form.get("login") or [""])[0].strip()
    return typed, (form.get("password") or [""])[0], (form.get("next") or [""])[0]


def login_html(template, login, target):
    return page_field(template, "{{login}}", login[:254]).replace("{{next}}", target)


def oidc_form(body, client, redirect):
    try:
        form = parse_qs(body.decode("ascii"), strict_parsing=True, max_num_fields=8, errors="strict")
    except (UnicodeError, ValueError):
        return "invalid_request", None, None
    if issue := oidc_grant(form, client, redirect):
        return issue, None, None
    return None, form["code"][0], form["code_verifier"][0]


def oidc_ticket_body(body, prefix):
    payload = json.loads(body) if body is not None else None
    return oidc_ticket(payload, prefix)


def oidc_issue_code(digest, session, binding, flow, now, lifetime):
    return [("DELETE FROM cleaner_oidc_codes WHERE expires <= ?", (now,)),
            ("INSERT INTO cleaner_oidc_codes(digest, session_digest, client_binding, challenge, nonce, expires)"
             " VALUES(?, ?, ?, ?, ?, ?)", (digest, session, binding, flow.challenge, flow.nonce, now + lifetime))]


def oidc_token_write(token, session, binding, source, now, lifetime, renew):
    sql = "INSERT INTO cleaner_oidc_tokens(digest,session_digest,client_binding,expires) VALUES (?, ?, ?, ?)"
    if renew:
        sql += " ON CONFLICT(digest) DO UPDATE SET expires=excluded.expires"
    return sql, (token, session, binding, min(now + lifetime, source["expires"]))


def oidc_redeem(digest, binding, now):
    return ("DELETE FROM cleaner_oidc_tokens WHERE digest = ? AND client_binding = ? AND expires > ?"
            " RETURNING session_digest", (digest, binding, now))


def session_create(uid, digest, csrf, now, lifetime, device):
    return [("DELETE FROM sessions WHERE expires <= ?", (now,)),
            ("INSERT INTO sessions(digest, user_id, csrf, expires, renewed, seen, created, device, active)"
             " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (digest, uid, csrf, now + lifetime, now, now, now, device, now))]


def session_change(session, digest, now, lifetime):
    if session is None:
        return "DELETE FROM sessions WHERE digest = ?", (digest,)
    if session[2]:
        return "UPDATE sessions SET expires = ?, renewed = ? WHERE digest = ?", (now + lifetime, now, digest)


def session_drop(uid, keep):
    if keep is None:
        return "DELETE FROM sessions WHERE user_id = ? RETURNING digest", (uid,)
    return "DELETE FROM sessions WHERE user_id = ? AND digest != ? RETURNING digest", (uid, keep)
