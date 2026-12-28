"""Подготовка настроек службы и писем. Сетевые подключения и криптография остаются на сервере."""
from .reference_agent_json import json_decode, json_encode
from .reference_delivery_rules import smtp_apply, smtp_control, smtp_environment
from .reference_mail_forms import smtp_fields
from .reference_server_fields import oidc_endpoint, oidc_settings, service_origins


def service_config_fields(env, required, validate, path, hairpin):
    missing = [k for k in required if not env.get(k)]
    if missing:
        raise RuntimeError("не заданы переменные окружения: " + ", ".join(missing))
    validate(env["STUDIO_DATA_KEY"])
    alternate, spark = service_origins(env.get("STUDIO_ALTERNATE_ORIGIN", ""), env.get("STUDIO_SPARK_CHAT_URL", ""))
    return dict(data_key=env["STUDIO_DATA_KEY"], db_path=path(env["STUDIO_DB"]), media_dir=path(env["STUDIO_MEDIA_DIR"]),
                origin=env["STUDIO_ORIGIN"], hairpin_ip=env.get("STUDIO_HAIRPIN_IP", hairpin),
                cleaner_ca=path(env["STUDIO_CLEANER_CA"]) if env.get("STUDIO_CLEANER_CA") else None,
                alternate_origin=alternate, spark_chat_url=spark, managed_https=env.get("STUDIO_MANAGED_HTTPS") == "1")


def service_oidc_fields(env, names, origin, split):
    def endpoint(text, path):
        if not oidc_endpoint(text, path):
            return False
        try:
            parts = split(text)
            return parts.hostname is not None and (parts.port is None or parts.port > 0)
        except ValueError:
            return False

    redirect, secret, pem = (env.get(name, "") for name in names)
    if not any((redirect, secret, pem)):
        return None
    issuer = origin.rstrip("/")
    if (not endpoint(issuer, "") or not endpoint(redirect, "/login/studio/callback")
            or not oidc_settings(secret, len(pem))):
        raise RuntimeError("Неполная или неверная конфигурация STUDIO_CLEANER_OIDC_*")
    return issuer, redirect, secret, pem


def smtp_env_fields(env, default):
    mode = env.get("STUDIO_SMTP_TLS", default)
    try:
        port = int(env.get("STUDIO_SMTP_PORT", 0))
    except ValueError:
        port = 0
    return smtp_environment(env, mode, port)


def smtp_read_settings(db, environment, decrypt, invalid):
    row = db.execute("SELECT value FROM settings WHERE key='smtp'").fetchone() if db is not None else None
    if not row:
        return environment(), False
    try:
        return json_decode(decrypt(row[0])), False
    except invalid:
        return environment() | {"reenter": True}, True


def smtp_prepare_settings(body):
    if smtp_control(body.password):
        raise ValueError("control")
    config = smtp_fields(body.model_dump(exclude={"admin_password", "password"}))
    config["password"] = body.password
    return config


def smtp_save_settings(db, config, previous, seal):
    if not smtp_apply(config, previous):
        return False
    db.execute("INSERT INTO settings(key,value) VALUES('smtp',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (seal(config),))
    if config != previous:
        db.execute("DELETE FROM settings WHERE key = 'smtp_delivery'")
    return True


def smtp_delivery_status(db, config, configured):
    row = db.execute("SELECT value FROM settings WHERE key = 'smtp_delivery'").fetchone() if db is not None else None
    return {"configured": configured(config), "last": json_decode(row[0]) if row else None}


def smtp_record_delivery(db, config, code, settings, now):
    if db is not None and settings() == config:
        db.execute("INSERT INTO settings(key, value) VALUES('smtp_delivery', ?)"
                   " ON CONFLICT(key) DO UPDATE SET value = excluded.value", (json_encode({"at": now(), "code": code}),))


def https_admin_submission(raw, clear, upload):
    value = json_decode(raw)
    body = (clear if isinstance(value, dict) and "action" in value else upload).model_validate(value)
    return body.password, body.model_dump(exclude={"password"})
