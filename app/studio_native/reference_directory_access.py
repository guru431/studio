"""Настройка LDAP, проверка размещения, TLS и наборы доступных учётных записей."""
from .reference_agent_json import json_decode
from .reference_service_records import service_setting
from .reference_directory_identity import ldap_batches, ldap_filter, ldap_identities
from .reference_directory_settings import ldap_fields, ldap_public
from .reference_gateway_settings import ldap_environment, ldap_location_found, ldap_reuse


def directory_config(db, environment, decrypt, invalid):
    row = service_setting(db, "ldap") if db is not None else None
    if row is not None:
        try:
            config = json_decode(decrypt(row[0]))
        except (invalid, ValueError):
            return {}, True
        return (config, False) if isinstance(config, dict) else ({}, True)
    config, reenter = ldap_environment(*(environment.get(f"STUDIO_LDAP_{key}", "") for key in
                                         ("URL", "BASE_DN", "GROUP_DN", "BIND_DN", "CA_PEM_B64")))
    config["bind_password"] = environment.get("STUDIO_LDAP_BIND_PASSWORD", "")
    return config, reenter


def directory_view(config, reenter):
    fields = config.copy()
    fields.pop("admin_password", None)
    password_set = bool(fields.pop("bind_password", ""))
    return ldap_public(fields, password_set, reenter)


def directory_prepare(body, previous):
    old, reenter = previous
    config = ldap_fields(body.model_dump(exclude={"admin_password", "bind_password"}))
    password = body.bind_password
    if password is None:
        password = old.get("bind_password", "") if ldap_reuse(config, old, reenter) else ""
    config["bind_password"] = password
    return config


def directory_transport(cfg, dn, password, timeout, protocol, factories):
    verify, info, simple = protocol
    tls, server, connection = factories
    context = tls(validate=verify, ca_certs_data=cfg.ca_pem, sni=cfg.host)
    target = server(cfg.host, port=cfg.port, use_ssl=cfg.ldaps, tls=context, get_info=info, connect_timeout=timeout)
    return connection(target, user=dn, password=password, authentication=simple, auto_referrals=False,
                      receive_timeout=timeout, raise_exceptions=True)


def directory_bind(conn, ldaps):
    conn.open(read_server_info=False)
    if not ldaps and not conn.start_tls(read_server_info=False):
        return False
    return bool(conn.bind(read_server_info=False))


def directory_locations(conn, cfg, timeout, scope, attr, control):
    build, domain = control
    for dn, selector in ((cfg.base, "(objectClass=*)"), (cfg.group, "(objectClass=group)")):
        conn.search(dn, selector, search_scope=scope, attributes=[attr], size_limit=1,
                    time_limit=timeout, controls=[build(domain, True, None)])
        if not ldap_location_found(conn.result, conn.response):
            return False
    return True


def directory_find(conn, cfg, selector, limit, timeout, control):
    build, domain = control
    filters = ldap_filter(cfg.group, selector)
    conn.search(cfg.base, filters, attributes=["objectGUID"], size_limit=limit, time_limit=timeout,
                controls=[build(domain, True, None)])
    if conn.result["result"] != 0:
        return None
    try:
        return ldap_identities(conn.response)
    except ValueError:
        return None


def directory_eligible(conn, cfg, guids, search):
    allowed = set()
    for selector, size in ldap_batches(guids):
        allowed.update(search(conn, cfg, selector, size))
    return allowed
