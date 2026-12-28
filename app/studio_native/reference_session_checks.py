"""Проверки запроса, смена сессии, добавление и проверка ключа входа."""
from .reference_account_delivery import login_family
from .reference_http_views import device_class
from .reference_agent_json import json_encode


def session_gate(request, uid, csrf, screen, settings, checks):
    cookie, header, mail_paths, screen_paths = settings
    compare, digest, has_mail, blocks = checks
    if request.method != "GET" and not compare(request.headers.get(header, "").encode(), csrf.encode()):
        return 403, None
    key = digest(request.cookies[cookie])
    path = request.url.path
    if not has_mail(uid) and path not in mail_paths and path not in screen_paths:
        return 428, None
    restricted = screen and path not in screen_paths and blocks(request, uid, key)
    return (423 if restricted else 200), key


def login_device(uid, replaced, agent, ip, callbacks):
    from .reference import session_device
    digest, end, start, remember, notice, record = callbacks
    if replaced:
        end(digest(replaced))
    device = device_class(agent)
    value, _ = start(uid, device)
    key = digest(value)
    remember(key, agent, ip)
    browser, system, _ = session_device(agent)
    family = login_family(browser)
    due = notice(uid, device, family, ip)
    record(uid, "login", digest=key, ip=ip, detail=family)
    return value, device, browser, system, due


def passkey_assert(db, uid, credential, challenge, scope, verify, now):
    rp_id, origin, sign_in = scope
    sent_id = credential.get("id")
    row = None
    if isinstance(sent_id, str):
        row = db.execute("SELECT id, public_key, sign_count FROM passkeys WHERE id = ? AND user_id = ?"
                               " AND (? = 0 OR login_rp_id = ?)", (sent_id, uid, sign_in, rp_id)).fetchone()
    if challenge is None or row is None:
        raise ValueError("нет вызова или ключа")
    verified = verify(
        credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
        credential_public_key=row["public_key"], credential_current_sign_count=row["sign_count"],
        require_user_verification=True)
    db.execute("UPDATE passkeys SET sign_count = ?, used = ? WHERE id = ?",
                     (verified.new_sign_count, now(), row["id"]))


def passkey_register(db, uid, key_id, verified, body, allowed, scope):
    now, rp_id = scope
    sent = body.credential["response"].get("transports")
    transports = [t for t in sent if isinstance(t, str) and t in allowed] if isinstance(sent, list) else []
    db.execute("INSERT INTO passkeys(id, user_id, public_key, sign_count, transports, name, created, login_rp_id)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (key_id, uid, verified.credential_public_key,
                                                            verified.sign_count, json_encode(transports), body.name, now,
                                                            rp_id if body.sign_in else None))
