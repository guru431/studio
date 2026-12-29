"""Настройка доставки и формирование запросов push и ntfy."""
from .reference_agent_json import json_bytes
from .reference_connection_rules import ntfy_origin
from .reference_delivery_rules import push_headers
from .reference_device_updates import notify_clear_subscriptions, notify_endpoint
from .reference_notification_store import notify_subscribe
from .reference_notices import ntfy_fields
from .reference_service_records import service_setting
from .reference_url_fields import unurl64, url64


def push_vapid_key(db, decrypt, invalid, new_key, ec):
    row = service_setting(db, "vapid")
    if row is None:
        return new_key(), False
    try:
        raw = unurl64(decrypt(row[0].encode("ascii")))
        return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1()), False
    except (invalid, ValueError):
        key = new_key()
        notify_clear_subscriptions(db)
        return key, True


def push_signing_input(parts, now, lifetime, origin):
    header = {"typ": "JWT", "alg": "ES256"}
    fields = {"aud": f"{parts.scheme}://{parts.hostname}", "exp": int(now) + lifetime, "sub": origin}
    return url64(json_bytes(header, compact=True)) + "." + url64(json_bytes(fields, compact=True))


def push_authorization(signing, r, s, public):
    return f"vapid t={signing}.{url64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={public}"


def push_request(row, payload, ttl, sign, encrypt):
    endpoint = row["endpoint"]
    headers = push_headers(ttl, sign(endpoint))
    content = encrypt(payload, unurl64(row["p256dh"]), unurl64(row["auth"]))
    return endpoint, headers, content


def push_subscription_keys(keys, ec):
    try:
        p256dh, auth = unurl64(keys.p256dh), unurl64(keys.auth)
        if len(p256dh) != 65 or p256dh[0] != 4 or len(auth) != 16:
            return None
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    except ValueError:
        return None
    return p256dh, auth


def push_current_device(db, digest, public, mark):
    row = notify_endpoint(db, digest)
    return {"key": public(), "subscribed": row is not None, "endpoint": mark(row["endpoint"]) if row else None}


def push_register(db, uid, digest, body, validators, callbacks):
    allowed, keys_for = validators
    vapid_key, session_lang, now = callbacks
    if not allowed(body.endpoint):
        return "endpoint"
    keys = keys_for(body.keys)
    if keys is None:
        return "keys"
    vapid_key()
    lang = body.lang or session_lang(digest)
    notify_subscribe(db, uid, digest, body.endpoint, (url64(keys[0]), url64(keys[1])), now(), lang)


def ntfy_server(value, parse, allowed):
    url = parse(value.strip().rstrip("/"))
    if ntfy_origin(url) and allowed(url):
        return str(url).rstrip("/")


def ntfy_request(row, title, body, origin, href, fallback, decrypt):
    headers = {}
    if row["token_enc"] is not None:
        headers["Authorization"] = f"Bearer {decrypt(row['token_enc'])}"
    click = origin.rstrip("/") + "/#/" + href
    fields = ntfy_fields(title, body, row["lang"], fallback, row["topic"], click)
    return row["server"] + "/", headers, fields


def notification_failures(results, test):
    issues = []
    for index, result in enumerate(results):
        if isinstance(result, Exception):
            if test:
                raise result
            issues.append((index, type(result).__name__))
    return issues
