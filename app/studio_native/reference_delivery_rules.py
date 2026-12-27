"""Настройки доставки и видимые поля сессий."""
from .reference_mail_forms import smtp_port
from .reference_notices import notice_screens
from .reference_account_view import account_sessions


def delivery_languages(rows):
    return sorted({row["lang"] for row in rows})


def ntfy_targets(rows, skip):
    return list({(row["server"], row["topic"]): row for row in rows if row["digest"] not in skip}.values())


def ntfy_previous(old, server):
    return old["token_enc"] if old and old["server"] == server else None


def ntfy_issue(status):
    if not 200 <= status < 300:
        return "ntfy не разрешил отправку — проверьте тему и токен" if status in (401, 403) else "ntfy отклонил уведомление"


def push_headers(ttl, authorization):
    return {"TTL": str(ttl), "Urgency": "high", "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "Authorization": authorization}


def notice_visible(screens, now, lifetime, digest, visible):
    for key in notice_screens(screens, now, lifetime, True):
        del screens[key]
    if visible:
        screens[digest] = now
    else:
        screens.pop(digest, None)


def smtp_environment(env, mode, port):
    return {"host": env.get("STUDIO_SMTP_HOST", ""), "sender": env.get("STUDIO_MAIL_FROM", ""),
            "tls": mode, "port": smtp_port(mode, port),
            "username": env.get("STUDIO_SMTP_USER", ""), "password": env.get("STUDIO_SMTP_PASSWORD", ""),
            "connect_ip": env.get("STUDIO_SMTP_CONNECT_IP", "").strip()}


def smtp_control(password):
    return any(ord(c) < 32 or ord(c) == 127 for c in password or "")


def smtp_destination(config):
    return (config["host"].strip().lower(), config["port"], config.get("connect_ip", ""), config["tls"])


def smtp_apply(config, previous):
    if config["password"] is None:
        if previous.get("password") and smtp_destination(config) != smtp_destination(previous):
            return False
        config["password"] = previous.get("password", "")
    return True


def mail_invite_links(token, configured, origin, alternate):
    origins = [configured] if configured else [origin.rstrip("/")] + ([alternate] if alternate else [])
    return [base + "/account/invite#" + token for base in origins]


def mail_invite_body(links):
    return ("Вы приглашены в Студию. Выберите логин и пароль по одноразовой ссылке, она действует 48 часов.\n"
            "You are invited to Studio. Choose a login and password with this one-time link,"
            " valid for 48 hours.\n\n" + "\n\nДругой адрес / Alternate address\n".join(links))


def mail_public_fields(data):
    return isinstance(data, dict) and all(isinstance(v, str) for v in data.values())


def session_cards(rows, current, handle):
    items = []
    for row in rows:
        item = dict(row)
        digest = item.pop("digest")
        items.append(dict(item, id=handle(digest), current=digest == current))
    return account_sessions(items)


def profile_exa_key(raw, maximum):
    key = raw.strip()
    if not 1 <= len(key) <= maximum:
        raise ValueError(f"ключ Exa — от 1 до {maximum} знаков")
    if not all(" " <= c <= "~" for c in key):
        raise ValueError("ключ Exa — только латиница, цифры и знаки ASCII: проверьте, не попали ли кириллица или особый пробел")
    return key
