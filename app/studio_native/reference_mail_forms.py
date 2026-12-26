"""Эталон форм почты и представления приглашений."""
import ipaddress
import re
from email.utils import parseaddr

EMAIL_RE = re.compile(r"[a-z0-9!#$%&'*+/=?^_`{|}~.-]+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}")  # после lower(); re.I сопоставил бы «ſ» и «ı» с s и i
DEVICE_WORDS = {"phone": ("телефон", "phone"), "computer": ("компьютер", "computer")}


def email_address(value: str) -> str | None:
    value = value.strip().lower()
    if (len(value) > 254 or not EMAIL_RE.fullmatch(value) or ".." in value
            or value.startswith(".") or ".@" in value
            or len(value.split("@")[0]) > 64
            or any(not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
                   for label in value.split("@")[-1].split("."))):
        return None
    return value


def smtp_port(mode, port):
    return port if 1 <= port <= 65535 else {"ssl": 465, "plain": 25}.get(mode, 587)


def smtp_public(config, password_set, delivery):
    return {**{k: v for k, v in config.items() if k not in ("password", "reenter")},
            "password_set": password_set, "reenter": bool(config.get("reenter")),
            "delivery": delivery}


def smtp_fields(data):
    config = data.copy()
    for key in ("host", "sender", "connect_ip"):
        config[key] = config[key].strip()
    if any(any(ord(c) < 32 or ord(c) == 127 for c in value) for value in config.values() if isinstance(value, str)):
        raise ValueError("control")
    host = config["host"]
    if not host or any(c in host for c in "/\\@?# "):
        raise ValueError("host")
    if config["connect_ip"]:
        config["connect_ip"] = str(ipaddress.ip_address(config["connect_ip"]))
    _, address = parseaddr(config["sender"], strict=True)
    if not address or "@" not in address or any(c.isspace() for c in address):
        raise ValueError("sender")
    return config


def mail_invitation(row, now) -> dict:
    """Статус: принятое без учётки (`user_id` обнулило её удаление) — `deleted`, адрес можно пригласить снова."""
    return {"id": row["id"], "email": row["email"], "comment": row["comment"], "is_admin": bool(row["is_admin"]),
            "created": row["created"], "expires": row["expires"], "user_id": row["user_id"],
            "status": (("accepted" if row["user_id"] is not None else "deleted") if row["accepted"] is not None
                       else "revoked" if row["revoked"] is not None else "failed" if not row["sent"]
                       else "expired" if row["expires"] <= now() else "pending")}


def mail_invitations(rows, now):
    return [mail_invitation(row, now) for row in rows]


def mail_login_notice(moment, device, browser, system, ip):
    ru, en = DEVICE_WORDS.get(device, ("неизвестно", "unknown"))
    unknown = ("неизвестен", "unknown")
    return ("В вашу учётную запись Студии вошли с нового устройства, браузера или адреса.\n"
            f"Время: {moment}\nУстройство: {', '.join(filter(None, (ru, system)))}\n"
            f"Браузер: {browser or unknown[0]}\nАдрес: {ip}\n"
            "Если это были не вы, завершите эту сессию в «Настройки → Защита» и смените пароль.\n\n"
            "Someone signed in to your Studio account from a new device, browser or address.\n"
            f"Time: {moment}\nDevice: {', '.join(filter(None, (en, system)))}\n"
            f"Browser: {browser or unknown[1]}\nAddress: {ip}\n"
            "If it was not you, end this session in Settings → Security and change your password.")
