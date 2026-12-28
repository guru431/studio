"""Подготовка адресов исходящих запросов, параметры LDAP и профили моделей."""
from .reference_binary import base64_data
from .reference_endpoints import endpoint_key, endpoint_named, host_header
from .reference_providers import profile_values


def gateway_allowed(parsed, ports, allowlist):
    entry = endpoint_key(parsed, ports) if parsed is not None else None
    return entry is not None and entry in allowlist() and (parsed.scheme == "https" or not endpoint_named(parsed.host))


def gateway_same_origin(base, parsed, ports):
    if base is None or parsed is None:
        return False
    return ((parsed.scheme, parsed.host, parsed.port or ports.get(parsed.scheme)) ==
            (base.scheme, base.host, base.port or ports.get(base.scheme)))


def gateway_options(parsed, options, ports):
    headers = dict(options.get("headers") or {})
    result = {**options, "headers": headers, "follow_redirects": False}
    named = endpoint_named(parsed.host)
    if named:
        headers["Host"] = host_header(parsed, ports)
        result["extensions"] = {**(options.get("extensions") or {}), "sni_hostname": parsed.raw_host.decode("ascii")}
    return named, result


def gateway_addresses(infos):
    return list(dict.fromkeys(info[4][0] for info in infos))


def profile_text(value):
    if "\x00" in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise ValueError("недопустимые знаки")
    return value


def profile_write(cid, data, now):
    values = profile_values(data)
    if values is None:
        return "DELETE FROM connection_profiles WHERE connection_id = ?", (cid,)
    return ("INSERT INTO connection_profiles(connection_id, system_text, params, suggestions, model_params, updated) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(connection_id) DO UPDATE SET system_text = excluded.system_text, "
            "params = excluded.params, suggestions = excluded.suggestions, model_params = excluded.model_params, "
            "updated = excluded.updated", (cid, *values, now()))


def ldap_environment(address, base, group, bind, ca):
    config = dict(url=address, base=base, group=group, bind_dn=bind, enabled=bool(address))
    try:
        config["ca_pem"] = base64_data(ca).decode("ascii").strip()
    except ValueError:
        return config, True
    return config, False


def ldap_reuse(config, old, reenter):
    return not reenter and all(config[k] == old.get(k, "") for k in ("url", "bind_dn", "ca_pem"))


def ldap_location_found(result, entries):
    return result["result"] == 0 and len(entries) == 1 and entries[0]["type"] == "searchResEntry"
