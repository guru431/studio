"""Атрибуты домена, идентификаторы AD и параметры перехода в Cleaner."""
import base64
import html
import json
from urllib.parse import urlencode
from uuid import UUID

from .reference_directory_settings import ldap_endpoint


def ldap_connection(config, factory):
    base, group, dn, password = (config.get(key, "") for key in ("base", "group", "bind_dn", "bind_password"))
    host, port, ldaps = ldap_endpoint(config.get("url", ""), base, group, dn)
    if not password:
        raise ValueError()
    return factory(host, port, ldaps, base, group, dn, password, config.get("ca_pem") or None)


def ldap_filter(group, selector):
    from ldap3.utils.conv import escape_filter_chars
    return ("(&(objectCategory=person)(objectClass=user)(!(userAccountControl:1.2.840.113556.1.4.803:=2))"
            f"(memberOf:1.2.840.113556.1.4.1941:={escape_filter_chars(group)}){selector})")


def ldap_login(login):
    from ldap3.utils.conv import escape_filter_chars
    attribute = "userPrincipalName" if "@" in login else "sAMAccountName"
    return f"({attribute}={escape_filter_chars(login)})"


def ldap_guid_filter(guid):
    from ldap3.utils.conv import escape_bytes
    return f"(objectGUID={escape_bytes(UUID(guid).bytes_le)})"


def ldap_batches(guids):
    result = []
    for pos in range(0, len(guids), 100):
        batch = guids[pos:pos + 100]
        result.append(("(|" + "".join(map(ldap_guid_filter, batch)) + ")", len(batch)))
    return result


def ldap_identities(entries):
    found = set()
    for entry in entries:
        values = entry.get("raw_attributes", {}).get("objectGUID", [])
        if entry["type"] != "searchResEntry" or len(values) != 1 or len(values[0]) != 16:
            raise ValueError()
        found.add(str(UUID(bytes_le=values[0])))
    return found


def ldap_removed(rows, allowed):
    return [row for row in rows if row["ldap_guid"] not in allowed]


def oidc_basic(headers):
    if len(headers) != 1 or len(headers[0]) > 384:
        return None
    scheme, _, raw = headers[0].partition(" ")
    if scheme.lower() == "basic":
        try:
            return base64.b64decode(raw, validate=True)
        except ValueError:
            return None


def oidc_continuation(cfg, flow):
    return json.dumps(("cleaner-oidc", cfg.issuer, cfg.redirect_uri, flow.state, flow.nonce, flow.challenge)).encode()


def oidc_pending(cfg, plaintext, flow):
    purpose, issuer, redirect, state, nonce, challenge = json.loads(plaintext)
    if (purpose, issuer, redirect) == ("cleaner-oidc", cfg.issuer, cfg.redirect_uri):
        return flow(state, nonce, challenge)


def oidc_return(redirect, state, params, resumed):
    location = redirect + "?" + urlencode({**params, "state": state})
    if not resumed:
        return location
    target = html.escape(location, quote=True)
    return ('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Cleaner</title>'
            f'<meta http-equiv="refresh" content="0;url={target}">'
            f'<p><a href="{target}">Перейти в Cleaner</a></p></html>')
