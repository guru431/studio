"""Выпуск и проверка кодов, подготовка писем и уведомлений."""
from .reference_agent_json import json_decode
from .reference_delivery_rules import mail_public_fields
from .reference_identity_records import mail_consume, mail_consume_bridge, mail_recovery_account, mail_recipient
from .reference_mail_store import mail_token_record


def _bridge_secret(digest, code, security, hmac):
    return hmac.digest(security.derivation_seed().encode(), (digest + ":" + code).encode(), "sha256").hex()


def mail_token_values(password, kind, code, security, hmac):
    token = security.new_token()
    digest = security.digest(token)
    if kind == "bridge" and code:
        secret = _bridge_secret(digest, code, security, hmac)
    else:
        secret = security.digest(token + ":" + code) if code else None
    return token, digest, security.digest(password), secret


def mail_token_lookup(db, token, kind, now, attempts, digest, enabled):
    row = mail_token_record(db, digest(token), kind, now, attempts, digest)
    if row is not None and kind in ("login", "bridge") and enabled(row["user_id"]):
        return None
    return row


def mail_public_data(raw):
    try:
        data = json_decode(raw)
    except ValueError:
        return None
    return data if mail_public_fields(data) else None


def mail_prepare_challenge(db, uid, request, kind, target, lifetime, actions):
    ready, client_ip, throttle, randbelow, new = actions
    row = mail_recipient(db, uid)
    ready()
    ip = client_ip(request)
    throttle("code-user", str(uid), 5, 900)
    throttle("code-ip", ip, 20, 900)
    code = f"{randbelow(1000000):06d}"
    token = new(uid, kind, row["email"], lifetime, code=code, next_=target)
    return row["email"], ip, code, token


def mail_validate_code(db, row, token, code, kind, ip, hooks):
    reserve, security, hmac, record = hooks
    left = reserve(row["digest"])
    supplied = (_bridge_secret(row["digest"], code, security, hmac) if token is None
                else security.digest(token + ":" + code))
    if not hmac.compare_digest(supplied, row["secret_hash"]):
        record(row["user_id"], "login_code_fail", detail=kind, ip=ip)
        return left
    if token is None:
        consumed = mail_consume_bridge(db, row["user_id"], row["digest"])
    else:
        consumed = mail_consume(db, row["digest"])
    return None if consumed else 0


def mail_recovery_request(db, data, ip, seconds, hooks):
    throttle, error, new = hooks
    throttle("forgot-ip", ip, 20, 900)
    identity = data.get("login", "").strip().lower()
    throttle("forgot-identity", identity, 3, 900)
    row = mail_recovery_account(db, identity)
    if row:
        try:
            throttle("forgot-user", str(row["id"]), 5, 900)
        except error:
            return None
        return new(row["id"], "reset", row["email"], seconds), row["email"]


def mail_notice_moment(when, timezone, timestamp, zone):
    try:
        return timestamp(when, zone(timezone)).strftime("%Y-%m-%d %H:%M ") + timezone
    except (ValueError, KeyError):
        return timestamp(when, zone("UTC")).strftime("%Y-%m-%d %H:%M UTC")


def smtp_configured(config, modes):
    return bool(config.get("host") and config.get("sender")) and config.get("tls") in modes


def smtp_transport(config, modes, smtp, parse_ip):
    host, mode = config["host"], config["tls"]
    if not host or mode not in modes:
        raise ValueError("mail configuration")
    transport = smtp.SMTP_SSL if mode == modes.SSL else smtp.SMTP
    address = config.get("connect_ip", "")
    return host, config["port"], mode, transport, str(parse_ip(address)) if address else ""


def smtp_message(config, modes, make, recipient, subject, body):
    if not smtp_configured(config, modes):
        raise ValueError("mail configuration")
    message = make()
    message["From"], message["To"], message["Subject"] = config["sender"], recipient, subject
    message.set_content(body)
    return message
