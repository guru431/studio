"""Временные границы сессий, одноразовые вызовы и заголовки ответов."""
from .reference_history_queries import lock_expired
from .reference_http_views import static_cache


def session_view(row, now, renew, renew_sec, grace, user):
    if row["disabled"] or row["expires"] <= now:
        return None
    renewed = renew and now - row["renewed"] > renew_sec
    profile = user(row["id"], row["login"], row["name"], bool(row["is_admin"]),
                   row["theme"], row["default_connection_id"], row["default_model"])
    return profile, row["csrf"], renewed, lock_expired(row, now, grace)


def login_buckets(login, ip, hairpin):
    keys = [("pair", login, ip)]
    if ip != hairpin:
        keys.append(("ip", ip))
    return keys


def password_length(length, minimum, maximum):
    if length > maximum:
        return "long", f"пароль длиннее {maximum} символов"
    if length < minimum:
        return "short", f"пароль короче {minimum} символов"


def login_delay(fails, limit, cap):
    return min(2 ** (fails - limit), cap) if fails > limit else 0


def challenge_issue(records, key, challenge, now, ttl):
    for k in [k for k, (_, issued) in records.items() if now - issued > ttl]:
        del records[k]
    records[key] = (challenge, now)
    return challenge


def challenge_take(records, key, now, ttl):
    issued = records.pop(key, None)
    if issued is None or now - issued[1] > ttl:
        return None
    return issued[0]


def challenges_forget(records, digests):
    removed = set(digests)
    for key in [key for key in records if key[0] in removed]:
        del records[key]


def screen_state(row, policy, selected, locked, keys, csrf, limit):
    return {"locked": locked, "keys": keys, "csrf": csrf, "pin": bool(row["pin"]),
            "pin_left": max(0, limit - row["pin_fails"]), "pin_limit": limit,
            "sections": selected, "timeout": policy["screen_lock_timeout"], "enabled": bool(policy["screen_lock"])}


def admin_changed_fields(changes):
    return ", ".join(sorted(k if k != "pw_hash" else "password" for k in changes if k != "password_reset")) or "ничего"


def response_headers(headers, path, shared, account, csp, cleaner_origin, static):
    headers["X-Content-Type-Options"] = "nosniff"
    headers.setdefault("Referrer-Policy", "same-origin")
    if path in ("/share", "/f") or path.startswith(("/share/", "/f/")):
        headers.update(shared)
    if path.startswith("/account/"):
        headers.update(account)
    if headers.get("content-type", "").startswith("text/html"):
        origin = cleaner_origin() if path == "/" else ""
        frame = f"; frame-src 'self' {origin}" if origin else ""
        headers.setdefault("Content-Security-Policy", csp + frame)
    if path.startswith("/static/"):
        headers["Cache-Control"] = static_cache(path, *static)
