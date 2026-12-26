"""Эталон полей LDAP и представления настройки HTTPS без паролей и закрытых ключей."""
from urllib.parse import urlsplit

LDAP_FIELDS = ("url", "base", "group", "bind_dn", "ca_pem")


def ldap_fields(data):
    config = data.copy()
    for key in LDAP_FIELDS:
        config[key] = config[key].strip()
    return config


def ldap_public(config, password_set, reenter):
    return {**{key: config.get(key, "") for key in LDAP_FIELDS},
            "enabled": bool(config.get("enabled")), "password_set": password_set and not reenter,
            "reenter": reenter}


def ldap_endpoint(address, base, group, dn):
    url = urlsplit(address)
    port = url.port
    if (url.scheme not in ("ldap", "ldaps") or not url.hostname or url.username is not None or port == 0
            or url.path not in ("", "/") or url.query or url.fragment
            or any(c.isspace() or ord(c) < 32 or c in "\\%" for c in address)):
        raise ValueError()
    if not all((base.strip(), group.strip(), dn.strip())) or any(
        ord(c) < 32 or ord(c) == 127 for value in (base, group, dn) for c in value
    ):
        raise ValueError()
    ldaps = url.scheme == "ldaps"
    return url.hostname, port or (636 if ldaps else 389), ldaps


def https_public(origin, status):
    return {"port": urlsplit(origin).port or 443, **status}


def https_error(error, messages):
    code = {"busy": 409, "unavailable": 503, "apply": 503}.get(error, 422)
    return code, {"code": "https", "message": messages.get(error, messages["unavailable"])}
