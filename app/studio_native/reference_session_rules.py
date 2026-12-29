"""Вход и повторная проверка прав, блокировка, выбор и погашение второго фактора."""
from .reference_agent_json import json_decode
from .reference_identity_records import authenticator_redeem, login_mail_setting
from .reference_login_forms import login_fields
from .reference_mail_store import authenticator_advance
from .reference_screen import lock_route
from .reference_server_fields import authenticator_input


def session_requires_guard(path, public):
    return (path == "/api" or path.startswith("/api/")) and path not in public


def session_revalidate(request, cookie, paths, live, policy, admin):
    digest = getattr(request.state, "digest", None)
    if digest is None or request.scope.get("method") in ("GET", "HEAD"):
        return 200
    current = live(request.cookies.get(cookie), renew=False)
    if current is None:
        return 401
    user, _, _, screen = current
    if screen and request.url.path not in paths and policy.blocks(request, user.id, digest):
        return 423
    request.state.user, request.state.locked = user, screen
    if getattr(request.state, "admin_required", False):
        admin(request)
    policy.RESTRICTED.set(frozenset(policy.hidden(digest)) if screen else frozenset())
    return 200


def session_cache(headers, policy):
    if policy and policy["screen_lock"]:
        headers["Cache-Control"] = "no-store"
    else:
        headers.setdefault("Cache-Control", "no-store")


def session_blocks(request, uid, digest, row, expired, rules, readers):
    if not expired(row):
        return False
    result = lock_route(request.url.path, request.method, json_decode(row["screen_lock_sections"]), *rules)
    if isinstance(result, bool):
        return result
    kind, identifier = result
    scans, media, hidden = readers
    sections = scans(uid, identifier) if kind == "scan" else media(uid, identifier)
    return bool(sections & hidden(digest))


def session_protect_change(current, body):
    return bool(current["screen_lock"] and (not body.enabled or ({"sections", "timeout"} & body.model_fields_set)))


def session_login_form(body, request, oidc, identity):
    typed, password, target = login_fields(body)
    sso = target == oidc.LOGIN_NEXT and oidc.pending(request) is not None
    if target == oidc.LOGIN_NEXT and not sso:
        target = ""
    return typed, password, target, sso, identity(typed.lower())


def session_factor(db, uid, enabled):
    row = login_mail_setting(db, uid)
    if enabled(uid):
        return "totp"
    return "code" if row["email_codes"] else ""


def session_factor_response(path, token, redirect, set_cookie):
    response = redirect(path, status_code=303)
    set_cookie(response, token)
    response.headers["Cache-Control"] = "no-store"
    return response


def authenticator_match(secret, code, now, after, timing, generate, compare):
    duration, window = timing
    current = int(now // duration)
    for step in range(current - window, current + window + 1):
        if step > after and compare(generate(secret, step), code):
            return step


def authenticator_accept(db, uid, code, rules, hooks):
    digits, alphabet = rules
    read, now, matching, digest = hooks
    code, numeric = authenticator_input(code, digits, alphabet)
    secret = read(uid)
    if secret is None:
        return False, False
    if numeric:
        return authenticator_advance(db, uid, secret, code, now, matching), False
    redeemed = bool(code and authenticator_redeem(db, uid, digest(uid, code)))
    return redeemed, redeemed


def authenticator_attempt(uid, code, source, ip, limits, throttle, hooks):
    accept, record, notice = hooks
    throttle.throttle("totp-user", str(uid), *limits)
    if accept(uid, code, ip):
        throttle.refund("totp-user", str(uid))
        return True
    record(uid, "totp_fail", detail=source, ip=ip)
    notice(uid)
    return False


def authenticator_ticket(ticket, expected, lifetime, now, decrypt, decode):
    purpose, digest, secret_b32, issued = json_decode(decrypt(ticket.encode("ascii")))
    if purpose != "totp-setup" or digest != expected or not 0 <= now() - issued < lifetime:
        raise ValueError
    return secret_b32, decode(secret_b32)


def authenticator_recovery_codes(alphabet, count, choose):
    return ["".join(choose(alphabet) for _ in range(10)) for _ in range(count)]
