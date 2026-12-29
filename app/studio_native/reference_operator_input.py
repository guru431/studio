"""Эталон проверки команд изменения учёток и готовности ротации."""
import re

from .reference_database_handles import operator_update_admin
from .reference_service_records import operator_account, operator_create


def operator_admin_input(values, pattern, minimum, address):
    email = None
    if values.get("STUDIO_ADMIN_EMAIL"):
        try:
            email = address(values["STUDIO_ADMIN_EMAIL"])
        except ValueError:
            raise ValueError("нужен корректный STUDIO_ADMIN_EMAIL") from None
    login = values.get("STUDIO_ADMIN_LOGIN", "").strip().lower()
    password = values.get("STUDIO_ADMIN_PASSWORD", "")
    if not login or not password:
        raise ValueError("нужны STUDIO_ADMIN_LOGIN и STUDIO_ADMIN_PASSWORD")
    if not re.fullmatch(pattern, login):
        raise ValueError(f"логин должен подходить под {pattern}")
    if len(password) < minimum:
        raise ValueError(f"пароль короче {minimum} символов")
    return login, password, email


def operator_email_input(values, recover, pattern, address, load):
    login = values.get("STUDIO_ACCOUNT_LOGIN", "").strip().lower()
    codes = recover and values.get("STUDIO_EMAIL_CODES", "").strip().lower() == "off"
    totp = recover and values.get("STUDIO_TOTP", "").strip().lower() == "off"
    mail = values.get("STUDIO_ACCOUNT_EMAIL", "")
    try:
        email = None if recover and not mail.strip() else address(mail)
        cfg = load()
    except (ValueError, RuntimeError):
        raise ValueError("нужны корректные STUDIO_ACCOUNT_LOGIN, STUDIO_ACCOUNT_EMAIL и конфигурация") from None
    if email is None and not codes and not totp:
        raise ValueError("нужен STUDIO_ACCOUNT_EMAIL, STUDIO_EMAIL_CODES=off или STUDIO_TOTP=off")
    if not re.fullmatch(pattern, login) or not cfg.db_path.is_file():
        raise ValueError("учётка или база не найдена")
    return cfg.db_path, login, email, codes, totp


def operator_ensure_admin(conn, login, password, email, db, security, now):
    row = operator_account(conn, login)
    if row is None:
        if not email:
            return False, "для первого администратора нужен STUDIO_ADMIN_EMAIL"
        operator_create(conn, db.next_user_id(conn), login, security.hash_password(password), now(), email, db.DEFAULT_THEME)
        return True, f"администратор {login}: создан"
    if row["ldap_guid"] is not None:
        return False, "выберите отдельный логин локального администратора: эта учётка связана с LDAP"
    changed = not security.verify_password(password, row["pw_hash"])
    reset = (lambda: security.hash_password(password)) if changed else None
    if not operator_update_admin(conn, row["id"], reset):
        return False, ""
    return True, f"администратор {login}: " + ("пароль сменён, сессии закрыты" if changed else "уже есть, пароль прежний")


def operator_rotation_ready(cfg, target, backup, key, decode, spool):
    if decode(key) == decode(cfg.data_key) or not cfg.db_path.is_file() or target.exists() or backup.exists():
        raise ValueError("source or target unavailable")
    root = spool.root()
    return root is None or not any(spool.status(path).get("state") in (spool.ACTIVE | spool.INTERRUPTED)
                                   and spool.read(path / "job.json", {}).get("proxy_sealed")
                                   for path in spool.jobs(root))
