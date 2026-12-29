"""Вход в Cleaner, возобновление входа и обмен однократных разрешений."""
import hashlib

from .reference_agent_json import json_bytes
from .reference_cleaner_login import cleaner_authorize
from .reference_directory_identity import oidc_basic, oidc_continuation, oidc_pending
from .reference_login_forms import oidc_form, oidc_ticket_body
from .reference_oidc_fields import oidc_bearer, oidc_profile, oidc_request
from .reference_oidc_store import oidc_grant_owner, oidc_store_code, oidc_token_subject
from .reference_owner_lists import cleaner_renew_workspace
from .reference_url_fields import url64


def cleaner_signing_input(cfg, source, nonce, access, now, options):
    key, client, lifetime = options
    header = {"alg": "RS256", "kid": key, "typ": "JWT"}
    payload = {
        "iss": cfg.issuer, "aud": client, "sub": source["subject"], "nonce": nonce,
        "iat": now, "exp": now + lifetime, "preferred_username": source["login"],
        "at_hash": url64(hashlib.sha256(access.encode("ascii")).digest()[:16]),
    }
    return url64(json_bytes(header, compact=True)) + "." + url64(json_bytes(payload, compact=True))


def cleaner_jwks(numbers, kid):
    def number(value):
        return url64(value.to_bytes((value.bit_length() + 7) // 8, "big"))

    return {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": kid,
                      "n": number(numbers.n), "e": number(numbers.e)}]}


def cleaner_pending_flow(cfg, token, lifetime, now, key, hooks):
    fernet, flow = hooks
    if cfg is None or not token or len(token) > 2048:
        return None
    plaintext = fernet(key).decrypt_at_time(token.encode("ascii"), ttl=lifetime, current_time=int(now()))
    return oidc_pending(cfg, plaintext, flow)


def cleaner_continuation_cookie(cfg, flow, cipher, now, name, age):
    payload = oidc_continuation(cfg, flow)
    value = cipher.encrypt_at_time(payload, int(now())).decode("ascii")
    return dict(key=name, value=value, max_age=age, path="/", secure=True, httponly=True, samesite="lax")


def cleaner_login_action(db, cfg, flow, cookie, options, checks, issue):
    resumed, silent, lifetime = options
    session_digest, action = cleaner_authorize(cookie, resumed, silent, *checks)
    if action is not None:
        return action, None
    now, new, digest, binding = issue
    moment = now()
    code = new()
    oidc_store_code(db, digest(code), session_digest, binding(cfg), flow, moment, lifetime)
    return None, code


def cleaner_login_request(request, cfg, client, flow):
    if len(request.scope["query_string"]) > 2048:
        return None, "invalid_request", None, False
    params = request.query_params
    state, issue = oidc_request(params.multi_items(), client, cfg.redirect_uri)
    if issue is not None or state is None:
        return state, issue, None, False
    return state, None, flow(state, params["nonce"], params["code_challenge"]), params.get("prompt") == "none"


def cleaner_client_auth(headers, client, secret, compare):
    credentials = oidc_basic(headers.getlist("authorization"))
    return credentials is not None and compare(credentials, f"{client}:{secret}".encode("ascii"))


def cleaner_accepts_body(headers, expected):
    return headers.get("content-type", "").partition(";")[0].strip().lower() == expected


def cleaner_token_result(body, cfg, client, exchange):
    if body is None:
        return "invalid_request", None
    issue, code, verifier = oidc_form(body, client, cfg.redirect_uri)
    if issue:
        return issue, None
    result = exchange(cfg, code, verifier)
    return (None, result) if result else ("invalid_grant", None)


def cleaner_user_subject(db, cfg, headers, now, hooks):
    digest, binding, locked = hooks
    if access := oidc_bearer(headers.getlist("authorization")):
        moment = now()
        return oidc_token_subject(db, digest(access), binding(cfg), moment, locked)


def cleaner_redeem_ticket(db, cfg, body, prefix, workspace, lifetime, hooks):
    now, binding, digest, locked, mac = hooks
    try:
        token = oidc_ticket_body(body, prefix)
    except (ValueError, UnicodeError):
        return "invalid_request", None
    if token is None:
        return "invalid_token", None
    moment = now()
    client = binding(cfg)
    scope = "workspace-grant:" if workspace else "manual:"
    owner = oidc_grant_owner(db, digest(token), scope + client, moment, workspace, locked)
    if owner is None:
        return "invalid_token", None
    session, source = owner
    access = None
    if workspace:
        material = f"cleaner-workspace\0{client}\0{session}".encode("ascii")
        access = url64(mac(cfg.secret.encode("ascii"), material, "sha256"))
        cleaner_renew_workspace(db, digest(access), session, client, source, moment, lifetime)
    return None, oidc_profile(source, access)
