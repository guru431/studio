"""Вход Cleaner. Клиент, сессия и одноразовые выдачи проверяются сервером."""
import re

_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{16,128}")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")


def oidc_metadata(issuer):
    return {
        "issuer": issuer,
        "authorization_endpoint": issuer + "/oidc/authorize",
        "token_endpoint": issuer + "/oidc/token",
        "userinfo_endpoint": issuer + "/oidc/userinfo",
        "jwks_uri": issuer + "/oidc/jwks",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code"],
        "subject_types_supported": ["public"],
        "scopes_supported": ["openid"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "token_endpoint_auth_methods_supported": ["client_secret_basic"],
        "code_challenge_methods_supported": ["S256"],
        "claims_supported": ["iss", "aud", "sub", "nonce", "iat", "exp", "preferred_username", "at_hash"],
    }


def oidc_request(pairs, client, redirect):
    params = {}
    for key, value in pairs:
        params.setdefault(key, []).append(value)
    if (params.get("client_id") != [client] or params.get("redirect_uri") != [redirect]
            or len(params.get("state", [])) != 1 or not _OPAQUE.fullmatch(params["state"][0])):
        return None, "invalid_request"
    state = params["state"][0]
    if params.get("response_type") != ["code"] or params.get("response_mode", []) not in ([], ["query"]):
        return state, "unsupported_response_type"
    if params.get("scope") != ["openid"]:
        return state, "invalid_scope"
    if (params.get("code_challenge_method") != ["S256"] or len(params.get("code_challenge", [])) != 1
            or len(params.get("nonce", [])) != 1 or not _OPAQUE.fullmatch(params["nonce"][0])
            or not _TOKEN.fullmatch(params["code_challenge"][0]) or params.get("prompt", []) not in ([], ["none"])):
        return state, "invalid_request"
    return state, None


def oidc_grant(form, client, redirect):
    if form.get("grant_type") != ["authorization_code"]:
        return "unsupported_grant_type"
    if form.get("redirect_uri") != [redirect] or "client_secret" in form or (
        "client_id" in form and form["client_id"] != [client]
    ):
        return "invalid_grant"
    if len(form.get("code", [])) != 1 or len(form.get("code_verifier", [])) != 1:
        return "invalid_request"
    if not _TOKEN.fullmatch(form["code"][0]) or not _VERIFIER.fullmatch(form["code_verifier"][0]):
        return "invalid_grant"


def oidc_bearer(headers):
    if len(headers) == 1:
        scheme, _, access = headers[0].partition(" ")
        if scheme.lower() == "bearer" and _TOKEN.fullmatch(access):
            return access


def oidc_ticket(payload, prefix):
    token = payload.get("token") if isinstance(payload, dict) else None
    if isinstance(token, str) and token.startswith(prefix) and _TOKEN.fullmatch(token[len(prefix):]):
        return token


def oidc_profile(source, access):
    result = {"sub": source["subject"], "preferred_username": source["login"]}
    if access is not None:
        result["access_token"] = access
    return result
