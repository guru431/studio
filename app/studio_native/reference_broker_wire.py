"""Пакеты посредника медиа. Сеть и проверка ключа задания остаются у вызывающей стороны."""
import base64
import ipaddress
import re
from urllib.parse import unquote, urlsplit

from .reference_media_broker import proxy_headers, service_headers, service_route
from .reference_media_retry import broker_target


def worker_credential(header):
    lines = header.split(b"\r\n")
    request = lines[0].split()
    if len(request) != 3 or not request[1].startswith(b"/studio-"):
        return None
    auth = [line.partition(b":")[2].strip() for line in lines[1:] if line.partition(b":")[0].lower() == b"authorization"]
    return auth[0] if len(auth) == 1 else b""


def service_packet(raw, service):
    method, route, version = raw[0].decode("ascii").split()
    parsed = urlsplit(route)
    kind, path, destination = service_route(method, parsed, version, service)
    base, host, port = broker_target(destination, None)
    token = service.get(kind + "_key")
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
        raise ValueError("service credential")
    pin = service.get("asr_pin") if kind == "asr" else None
    tls = base.scheme == "https"
    if pin and (not tls or not re.fullmatch(r"sha256//[A-Za-z0-9+/]{43}=", pin)):
        raise ValueError("service pin")
    headers, length, expect = service_headers(raw)
    suffix = path + ("?" + parsed.query if parsed.query else "")
    head = (f"{method} {base.path.rstrip('/')}{suffix} HTTP/1.1\r\nHost: {base.netloc}\r\n"
            f"Authorization: Bearer {token}\r\nConnection: close\r\n").encode("ascii")
    return host, port, tls, pin, length, expect, head + headers + b"\r\n"


def proxy_packet(method, destination, http, raw, allowed, ports):
    if not method.isalpha() or http not in ("HTTP/1.0", "HTTP/1.1"):
        raise ValueError("request")
    tunnel = method == "CONNECT"
    parts, host, port = broker_target(destination, "https" if tunnel else None)
    if tunnel and (parts.path or parts.query):
        raise ValueError("tunnel")
    if not tunnel and parts.scheme != "http":
        raise ValueError("proxy scheme")
    if allowed is None and port not in ports:
        raise ValueError("download port")
    if allowed is not None and (host, port) not in allowed:
        raise ValueError("service")
    if tunnel:
        return host, port, None
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return host, port, (f"{method} {path} {http}\r\nHost: {parts.netloc}\r\n".encode("ascii")
                        + b"Connection: close\r\n" + proxy_headers(raw))


def proxy_connect(parts, host, port):
    address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    auth = b""
    if parts.username is not None:
        pair = unquote(parts.username) + ":" + unquote(parts.password or "")
        auth = b"Proxy-Authorization: Basic " + base64.b64encode(pair.encode()) + b"\r\n"
    return f"CONNECT {address} HTTP/1.1\r\nHost: {address}\r\n".encode() + auth + b"\r\n"


def socks_packets(proxy, host, port):
    ip = ipaddress.ip_address(host)
    port_bytes = port.to_bytes(2, "big")
    username = unquote(proxy.username or "").encode()
    password = unquote(proxy.password or "").encode()
    if proxy.scheme.startswith("socks4"):
        if ip.version != 4 or b"\0" in username:
            raise ValueError("SOCKS4 destination")
        return b"\x04\x01" + port_bytes + ip.packed + username + b"\0", None, None
    method = b"\x02" if proxy.username is not None else b"\x00"
    auth = None
    if method == b"\x02":
        auth = b"\x01" + bytes([len(username)]) + username + bytes([len(password)]) + password
    connect = b"\x05\x01\x00" + (b"\x01" if ip.version == 4 else b"\x04") + ip.packed + port_bytes
    return b"\x05\x01" + method, auth, connect


def socks_reply(data):
    version, status, _, address_type = data
    if version != 5 or status != 0:
        raise ValueError("SOCKS5 connection")
    if address_type == 3:
        return None
    if address_type not in (1, 4):
        raise ValueError("SOCKS5 address")
    return {1: 4, 4: 16}[address_type]


def broker_ips(result, public, public_ip):
    ips = list(dict.fromkeys(record[4][0] for record in result))
    if not ips or (public and not all(public_ip(ip) for ip in ips)):
        raise ValueError("address")
    return ips
