"""Вход и разрешения, проверка настроек и привязка устройства."""
from .reference_agent_json import json_decode
from .reference_directory_identity import ldap_login
from .reference_history_queries import lock_expired, lock_selection
from .reference_http_views import forwarded_ip
from .reference_record_access import section_protected
from .reference_user_settings import agent_choices


def session_client_ip(request):
    values = request.headers.getlist("x-forwarded-for")
    return forwarded_ip(values, request.client.host if request.client else "?")


def session_foreign_origin(request, origin_for):
    origin = request.headers.get("origin")
    return origin is not None and origin != origin_for(request)


def session_login_paused(keys, check):
    return any(check(key) for key in keys)


def session_login_page(request, cookie, oidc, user, redirect, page):
    sso = request.query_params.get("continue") == "cleaner" and oidc.pending(request) is not None
    if user(request.cookies.get(cookie), renew=False):
        if sso:
            return redirect(oidc.RESUME_PATH, status_code=303, headers=oidc.HEADERS)
        return redirect("/", status_code=303)
    return page(sso=sso)


def owner_timezone(value, zone, unknown):
    if value is not None:
        try:
            zone(value)
        except (unknown, ValueError):
            raise ValueError("unknown timezone") from None
    return value


def owner_agent_defaults(value, bridge, efforts, access):
    models = {**dict.fromkeys(bridge.ACP_CATALOGS, bridge.OPENCODE_MODEL_ID), "deepseek": bridge.DEEPSEEK_MODEL_ID}
    return agent_choices(value, models, bridge.MODEL_ID, efforts, bridge.CODEX_EFFORTS, access)


def owner_share_label(blob, decrypt, invalid):
    if blob is not None:
        try:
            return decrypt(blob)
        except invalid:
            return None


def session_lock_timeout(value):
    if value is None:
        raise ValueError("укажите время ожидания")
    return value


def session_lock_policy(row, section, now, grace):
    return lock_expired(row, now, grace) and section_protected(row, section)


def session_hidden_sections(row, now, grace, sections):
    if not lock_expired(row, now, grace):
        return set()
    return lock_selection(json_decode(row["screen_lock_sections"]), sections)


def session_media_locked(uid, media_id, selected, viewer, sections):
    return bool(selected and viewer in (None, uid) and sections(uid, media_id) & selected)


def session_passkey_origin(request, origin_for, parse):
    origin = origin_for(request)
    if origin is not None:
        return parse(origin).hostname, origin


def authenticator_available(status, error):
    if status == "reenter":
        raise error(503, {"code": "totp_unavailable",
                          "message": "Настройки аутентификатора недоступны. Обратитесь к администратору."})
    return status == "on"


def authenticator_passkey_login(request, accounts, enabled):
    token = request.cookies.get(accounts.CHALLENGE_COOKIE, "")
    row = accounts.token_row(token, "totp")
    if not enabled(row["user_id"]):
        raise accounts.invalid_token()
    return token, row


def directory_settings_active(configuration, connection, unavailable):
    config, reenter = configuration
    if reenter or not config.get("enabled"):
        raise unavailable()
    try:
        return connection(config)
    except ValueError:
        raise unavailable() from None


def directory_identity_lookup(conn, cfg, login, search):
    found = search(conn, cfg, ldap_login(login), 2)
    return next(iter(found)) if len(found) == 1 else None
