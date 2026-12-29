"""Вход и повторное подтверждение, проверка вызовов ключей входа."""
from .reference_agent_json import json_decode, json_encode
from .reference_identity_records import authenticator_record, authenticator_login, mail_recipient
from .reference_login_store import login_confirm_prepare, login_confirm_finish
from .reference_session_checks import session_gate, passkey_register
from .reference_session_state import login_delay


def session_admin(request):
    user = getattr(request.state, "user", None)
    if user is not None and user.is_admin:
        request.state.admin_required = True
        return user


def session_admit(request, live, settings, checks, response):
    status, renewed, digest, user = 401, False, None, None
    if live is not None:
        user, csrf, renewed, screen = live
        status, digest = session_gate(request, user.id, csrf, screen, settings, checks)
        if status == 200:
            request.state.user, request.state.csrf = user, csrf
            request.state.locked, request.state.digest = screen, digest
            return status, None, user, digest, renewed
    code, message = {
        401: ("login", "нужен вход"), 403: ("csrf", "обновите страницу"),
        428: ("email_required", "Подтвердите почту учётной записи"),
        423: ("screen_locked", "студия заперта"),
    }[status]
    options = {"headers": {"Cache-Control": "no-store"}} if status in (423, 428) else {}
    error = response({"detail": {"code": code, "message": message}}, status_code=status, **options)
    return status, error, user, digest, renewed


def session_password_start(db, uid, password, digest, limit, dummy, hooks):
    if not password:
        return 422, None
    locked, failures, bucket, now = hooks
    key = "pw", uid, digest
    if locked(key) or failures(uid) >= limit:
        return 429, None
    attempt, row = login_confirm_prepare(db, uid, key, bucket, now)
    return 200, (key, attempt, row, row["pw_hash"] if row else dummy)


def session_password_finish(db, uid, digest, confirmed, fields, hooks):
    stored, attempt, key = fields
    valid, now, bucket = hooks
    if not confirmed or not valid(uid, stored):
        return 403
    return 200 if login_confirm_finish(db, uid, digest, attempt, now(), key, bucket) else 401


def session_login_response(uid, next_, as_json, value, routes, factories, cookies):
    has_email, login_target = routes
    json_response, redirect = factories
    set_cookie, clear_file = cookies
    target = login_target(next_) if has_email(uid) else "/account/email"
    response = (json_response({"next": target}, headers={"Cache-Control": "no-store"}) if as_json
                else redirect(target, status_code=303, headers={"Cache-Control": "no-store"}))
    set_cookie(response, value)
    clear_file(response)
    return response


def session_login_failure(row, ok, source, ip, name, limits, hooks):
    record, failures = hooks
    if row is not None and not ok:
        record(row["id"], "login_fail", detail=source, ip=ip)
    return login_delay(failures(name), *limits)


def session_logout(request, cookie, clear, hooks, responses):
    digest, end, record, client_ip = hooks
    redirect, clear_file = responses
    value = request.cookies.get(cookie)
    if value:
        key = digest(value)
        user_id = end(key)
        if user_id is not None:
            record(user_id, "logout", digest=key, ip=client_ip(request))
    response = redirect("/login", status_code=303)
    response.delete_cookie(cookie, path="/", secure=True, httponly=True, samesite="lax")
    clear_file(response)
    response.headers["Clear-Site-Data"] = clear
    return response


def authenticator_state(db, uid, decrypt, decode, invalid):
    row = authenticator_record(db, uid)
    if row is None or row[0] is None:
        return "off", None
    try:
        secret = decode(decrypt(row[0]))
    except (invalid, ValueError):
        return "reenter", None
    return ("on", secret) if secret else ("reenter", None)


def authenticator_notice(db, uid, duration, message, hooks):
    throttle, error, push, mail = hooks
    try:
        throttle("totp-notice", str(uid), 1, duration)
    except error:
        return None
    push.notify_later(uid, message, "settings/security", "totp-fail", title=push.STUDIO)
    email = mail_recipient(db, uid)["email"]
    if email and mail.configured(mail.settings()):
        return email


def authenticator_issue_challenge(db, uid, request, target, accounts, ip):
    accounts.throttle("code-user", str(uid), 5, 900)
    accounts.throttle("code-ip", ip(request), 20, 900)
    row = mail_recipient(db, uid)
    return accounts.new_token(uid, "totp", row["email"] or "", accounts.CODE_SEC, next_=target)


def authenticator_verify_challenge(token, code, ip, accounts, verify):
    row = accounts.token_row(token, "totp")
    left = accounts.reserve_code_attempt(row["digest"])
    if not verify(row["user_id"], code, "login", ip):
        return None, left
    accounts.delete_token(token)
    return row, None


def authenticator_passkey(request, data, token, row, accounts, verify):
    try:
        credential = json_decode(data.get("credential", ""))
    except (ValueError, RecursionError):
        return False
    if not isinstance(credential, dict):
        return False
    accounts.reserve_code_attempt(row["digest"])
    verify(request, row["user_id"], row["digest"], credential)
    accounts.delete_token(token)
    return True


def authenticator_setup(db, uid, digest, size, hooks):
    random, encode, encrypt, now, uri = hooks
    secret = encode(random(size)).decode("ascii")
    ticket = encrypt(json_encode(["totp-setup", digest, secret, now()])).decode("ascii")
    login = authenticator_login(db, uid)
    return json_encode({"secret": secret, "uri": uri(secret, login), "ticket": ticket})


def passkey_verify_registration(credential, challenge, rp, origin, verify):
    if challenge is None:
        raise ValueError("нет вызова")
    return verify(credential=credential, expected_challenge=challenge, expected_rp_id=rp, expected_origin=origin,
                  require_user_verification=True)


def passkey_save_registration(db, uid, verified, body, transports, rp, hooks):
    encode, now, handle = hooks
    key_id = encode(verified.credential_id)
    created = now()
    passkey_register(db, uid, key_id, verified, body, transports, (created, rp))
    return {"id": handle(key_id), "name": body.name, "created": created, "used": None}


def session_unlocked(request, method, now, unlocked, forget, journal):
    unlocked(request, now())
    forget(request)
    journal(request, "unlock", method)
