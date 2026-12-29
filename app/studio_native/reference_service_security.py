"""Настройка службы и форматы хешей. Ключи и пароли обрабатывают штатные библиотеки."""
import base64

from .reference_agent_json import json_bytes, json_decode
from .reference_directory_settings import https_error
from .reference_service_inputs import service_config_fields, service_oidc_fields
from .reference_service_records import service_setting
from .reference_session_store import session_remember


def service_oidc_config(env, names, origin, split, create, crypto):
    fields = service_oidc_fields(env, names, origin, split)
    if fields is None:
        return None
    issuer, redirect, secret, pem = fields
    decode, load, unsupported, rsa = crypto
    try:
        key = load(decode(pem, validate=True), password=None)
    except (ValueError, TypeError, unsupported):
        raise RuntimeError("STUDIO_CLEANER_OIDC_SIGNING_KEY — нужен PEM RSA в Base64") from None
    if not isinstance(key, rsa) or key.key_size not in (2048, 3072, 4096):
        raise RuntimeError("STUDIO_CLEANER_OIDC_SIGNING_KEY — нужен ключ RSA 2048, 3072 или 4096 бит")
    return create(issuer, redirect, secret, key)


def service_configuration(env, required, validate, path, config, oidc):
    fields = service_config_fields(env, required, validate, path, config.hairpin_ip)
    return config(**fields, cleaner_oidc=oidc(fields["origin"]))


def service_password_record(password, cost, salt, scrypt):
    n, r, p = cost
    encoded = base64.b64encode(salt).decode()
    result = base64.b64encode(scrypt(password, salt, n, r, p)).decode()
    return f"scrypt${n}${r}${p}${encoded}${result}"


def service_password_upgrade(stored, minimum):
    algo, n, *_ = stored.split("$")
    return algo == "scrypt" and int(n) < minimum


def service_password_matches(password, stored, scrypt, compare, decode):
    try:
        algo, n, r, p, salt, want = stored.split("$")
        if algo != "scrypt":
            return False
        got = scrypt(password, decode(salt), int(n), int(r), int(p))
        return compare(got, decode(want))
    except ValueError:
        return False


def service_identifier_seed(db, name, decrypt, config):
    row = service_setting(db, name)
    return decrypt(row[0]) if row is not None else config.data_key


def service_session_device(db, digest, user_agent, ip, device, parse):
    try:
        address = str(parse(ip))
    except ValueError:
        address = None
    session_remember(db, digest, user_agent, address, device)


def service_https_status(managed, directory):
    if managed:
        try:
            value = json_decode((directory / "status.json").read_bytes())
            if isinstance(value, dict):
                return value
        except (OSError, ValueError):
            pass
    return {}


def service_https_message(payload):
    return json_bytes(payload, compact=True, ensure_ascii=False) + b"\n"


def service_https_failure(reply, messages):
    if reply.get("ok") is not True:
        return https_error(reply.get("error", "unavailable"), messages)
