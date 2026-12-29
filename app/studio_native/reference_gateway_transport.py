"""Проверка адреса и выбор транспорта до получения ключа и первого обмена."""
import ipaddress

from .reference_gateway_settings import gateway_options, gateway_same_origin

_TRANSLATION = tuple(map(ipaddress.IPv6Network, ("64:ff9b::/96", "64:ff9b:1::/48", "::ffff:0:0:0/96")))


def gateway_public_ip(address, parse):
    try:
        ip = parse(address)
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast and not any(ip in prefix for prefix in _TRANSLATION)


def gateway_parse_url(url, parse, invalid):
    try:
        parsed = parse(url)
        parsed.host
        return parsed
    except (invalid, UnicodeError, ValueError, TypeError):
        return None


def gateway_listed_url(conn, url, parse, allowed, refused):
    parsed = parse(url)
    if parsed is None or not allowed(parsed):
        raise refused(f"подключение {conn.id}: адрес не из списка администратора")
    return parsed


def gateway_cleaner_guard(conn, url, settings, parse, ports, refused):
    if not getattr(conn, "routed", False):
        return
    base = parse(settings()["base_url"] or None)
    if not gateway_same_origin(base, parse(url), ports):
        raise refused(f"подключение {conn.id}: идёт только через Cleaner", "cleaner")


def gateway_resolve_target(url, ports):
    return url.raw_host.decode("ascii"), url.port or ports[url.scheme]


def gateway_pin_url(conn, url, addresses, public, refused):
    if not addresses or not all(public(a) for a in addresses):
        raise refused(f"подключение {conn.id}: имя разрешается во внутренний адрес", "internal")
    return url.copy_with(host=addresses[0])


def gateway_http_plan(conn, url, options, keyless, auth, ports, hooks):
    guard, listed, token = hooks
    guard(conn, url)
    parsed = listed(conn, url)
    pin, fields = gateway_options(parsed, options, ports)
    if not keyless:
        fields["headers"]["Authorization"] = auth if auth is not None else f"Bearer {token(conn)}"
    return parsed, pin, fields


def gateway_select_client(conn, state):
    if getattr(conn, "cert_pem", None):
        return state.pinned_http(conn.cert_pem)
    return state.CLEANER_HTTP if getattr(conn, "cleaner", False) else state.HTTP


def gateway_socket_plan(conn, url, certificate, hooks):
    guard, listed, named, header = hooks
    guard(conn, url)
    parsed = listed(conn, url)
    if certificate and parsed.scheme != "https":
        raise ValueError("сертификат есть только у https")
    name = parsed.raw_host.decode("ascii") if named(parsed) else None
    return parsed, name, None if certificate else header(parsed)


def gateway_ws_target(conn, parsed, name, host_header, ports, hooks):
    pinned, default, target = hooks
    context = None
    if parsed.scheme == "https":
        pem = getattr(conn, "cert_pem", None)
        context = pinned(pem) if pem else default()
    return target(host=parsed.host, port=parsed.port or ports[parsed.scheme], path=parsed.raw_path.decode("ascii"),
                  ssl=context, server_hostname=name, host_header=host_header)


def gateway_pinned_context(pem, ssl):
    context = ssl.create_default_context(cadata=pem)
    context.check_hostname = False
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


def gateway_http_client(verify, client, jar, policy):
    cookies = jar(policy=policy(allowed_domains=[]))
    return client(timeout=30, trust_env=False, cookies=cookies, verify=verify)


def gateway_cleaner_client(ca, shared, context, client):
    if ca is None:
        return shared
    trust = context()
    trust.load_verify_locations(cafile=ca)
    return client(trust)
