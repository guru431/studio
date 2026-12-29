"""Привязка компьютера, выбор подтверждения и проверка права на замену."""
from .reference_agent_json import json_decode
from .reference_bridge_connections import bridge_email_codes, bridge_enroll_device, bridge_rotate_key
from .reference_device_catalog import enrollment_fields


def enrollment_request(request, ip, body, maximum, auth, lookup, _refuse):
    if body is None:
        raise _refuse(ip, 413, "too_long", "слишком длинный запрос")
    try:
        data = json_decode(body)
    except ValueError:
        data = None
    rotate = request.url.path == "/api/agent/rotate"
    try:
        login, password, agent_name, code, next_hash = enrollment_fields(data, maximum, rotate)
    except ValueError as exc:
        raise _refuse(ip, 422, *exc.args) from None
    name = auth.identity_name(login)
    device = None
    if rotate:
        device = lookup(request)
        if device is None or device["platform"] not in (None, "linux") or device["key_hash"] == next_hash:
            raise _refuse(ip, 401, "key", "ключ компьютера не принят", "замена ключа")
    if auth.locked(name, ip):
        raise _refuse(ip, 429, "locked", "слишком много попыток — подождите 15 минут")
    return name, password, agent_name, code, next_hash, device


def enrollment_needs_email(db, uid, device, ip, code, services):
    email_accounts, totp, _refuse, HTTPException = services
    if uid is None:
        raise _refuse(ip, 401, "login", "неверный логин или пароль")
    if device is not None and device["user_id"] != uid:
        raise _refuse(ip, 401, "key", "ключ компьютера не принят", "замена ключа")
    if not email_accounts.has_email(uid):
        raise _refuse(ip, 428, "email_required", "Сначала подтвердите почту в браузере Студии")
    if totp.enabled(uid):                # приложение-аутентификатор — вместо письма, как у входа
        if not code:
            raise HTTPException(428, {"code": "totp_code",
                                      "message": "Введите код приложения-аутентификатора и повторите пароль"})
        if not totp.verify(uid, code, "bridge", ip):
            raise _refuse(ip, 400, "wrong_code", "Неверный код приложения-аутентификатора")
    elif bridge_email_codes(db, uid):
        if not code:
            return True
        email_accounts.bridge_code(uid, code, ip=ip)
    return False


def enrollment_commit(db, uid, ip, device, fields, services, _refuse):
    name, agent_name, next_hash = fields
    bridge, security, now, record = services
    if device is not None:
        aid = device["id"]
        outcome = bridge_rotate_key(db, uid, device, next_hash, bridge.LINKS)
        if outcome == "device_online":
            raise _refuse(ip, 409, "device_online", "Остановите мост перед заменой ключа", "замена ключа")
        if outcome == "changed":
            raise _refuse(ip, 409, "changed", "ключ изменился. Проверьте привязку и повторите", "замена ключа")
        record(uid, "agent_key_rotate", device="мост", ip=ip)
        return {"agent_id": aid}
    aid, key = bridge_enroll_device(db, uid, agent_name, security, now)
    bridge.record(uid, aid, agent_name, "enroll", ip=ip)
    return {"agent_id": aid, "device_key": key, "login": name}


def enrollment_replaced(request, uid, aid, old, new, services):
    bridge, client_ip, record = services
    device, ip = bridge.device(request), client_ip(request)
    bridge.record(uid, new["id"], new["name"], "revoke", device=device, ip=ip)
    bridge.record(uid, aid, old["name"], "revoke", device=device, ip=ip)    # прежний ключ
    bridge.record(uid, aid, old["name"], "enroll", device=device, ip=ip)    # ключ нового компьютера
    record(uid, "agent_replace", digest=request.state.digest, ip=ip)
