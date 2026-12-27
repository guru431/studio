"""Поля конфигурации, одноразовых кодов и предпросмотра ответов."""
import hashlib
import re
from urllib.parse import quote, urlencode


def studio_revision(value):
    return value if re.fullmatch(r"[a-f0-9]{40}", value) else "development"


def studio_instance(origin):
    return hashlib.sha256(origin.rstrip("/").lower().encode()).hexdigest()[:16]


def service_origins(alternate, spark):
    return alternate.rstrip("/"), spark.strip().rstrip("/")


def oidc_endpoint(value, path):
    return value.isascii() and bool(re.fullmatch(r"https://[a-zA-Z0-9.\-:\[\]]+" + re.escape(path), value))


def oidc_settings(secret, length):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{43,128}", secret)) and length <= 8192


def service_proxy(parts):
    return bool(parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and not parts.query and not parts.fragment and parts.path in ("", "/"))


def lookup_route(mode):
    if mode not in ("direct", "proxy", "fallback"):
        raise ValueError("service route")
    return mode != "proxy", mode == "fallback"


def authenticator_input(value, digits, alphabet):
    code = re.sub(r"[\s-]", "", value).lower()
    if len(code) == digits and code.isascii() and code.isdigit():
        return code, True
    if len(code) == 10 and all(c in alphabet for c in code):
        return code, False
    return "", False


def authenticator_uri(secret, login, host, issuer, digits, period):
    label = quote(f"{issuer}:{login}@{host}" if host else f"{issuer}:{login}", safe="@:")
    return "otpauth://totp/" + label + "?" + urlencode({"secret": secret, "issuer": issuer, "algorithm": "SHA1",
                                                          "digits": digits, "period": period})


def backup_labels(codes):
    return [f"{c[:5]}-{c[5:]}" for c in codes]


def preview_size(text, limit):
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        return None
    return size if size <= limit else None


def preview_hold(views, uid, token, session, chat, document, timing):
    now, ttl = timing
    for owner in [owner for owner, kept in views.items() if kept[4] <= now]:
        del views[owner]
    views[uid] = (token, session, chat, document, now + ttl)


def preview_owner(views, uid, token, session):
    kept = views.get(uid)
    if kept is not None and kept[0] == token and kept[1] == session:
        return kept


def preview_check(views, uid, kept, row, now):
    if kept[4] <= now or row is None or row["protected_used"]:
        del views[uid]
        return False
    return True
