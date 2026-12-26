"""Проверка URL и заголовков брокера без открытия соединения."""
import re
from urllib.parse import urlsplit


def download_url(value):
    if not value or len(value) > 4096 or any(c.isspace() or ord(c) < 33 for c in value) or "\\" in value:
        raise ValueError("URL")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
        raise ValueError("HTTP(S) URL")
    _ = parts.port
    return parts


def download_proxy(value):
    if not value or len(value) > 1100 or any(c.isspace() or ord(c) < 33 or c in "\\\x7f" for c in value):
        raise ValueError("proxy")
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https", "socks4", "socks4a", "socks5", "socks5h")
            or not parts.hostname or parts.path or parts.query or parts.fragment or parts.port == 0
            or "%" in parts.hostname or "@" in parts.hostname):
        raise ValueError("proxy")
    return parts


def proxy_address(url):
    try:
        parts = download_proxy(url)
    except ValueError:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme}://{host}{port}"


def download_cookies(data):
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeError:
        lines = []
    saved = []
    for line in lines:
        if not line or line.startswith("#") and not line.startswith("#HttpOnly_"):
            continue
        fields = line.removeprefix("#HttpOnly_").split("\t")
        if (len(fields) == 7 and fields[0].lower().lstrip(".") in {"youtube.com", "www.youtube.com", "m.youtube.com"}
                and fields[1] in {"TRUE", "FALSE"} and fields[2].startswith("/") and fields[3] in {"TRUE", "FALSE"}
                and re.fullmatch("[0-9]{1,14}", fields[4]) and fields[5] and "\x00" not in line):
            saved.append(line)
    if saved:
        return "# Netscape HTTP Cookie File\n" + "\n".join(saved) + "\n"


def broker_request(raw):
    if any(b"\r" in line or b"\n" in line or b"\x00" in line for line in raw):
        raise ValueError("header")
    for line in raw[1:-2]:
        name, sep, _ = line.partition(b":")
        if not sep or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            raise ValueError("header")
    parts = raw[0].decode("ascii").split()
    if len(parts) != 3:
        raise ValueError("request")
    return tuple(parts)


def service_route(method, parsed, version, service):
    found = re.fullmatch(r"/studio-(asr|remote)/(\d{1,2})(/[^?#]*)", parsed.path)
    if not found or parsed.scheme or parsed.netloc or parsed.fragment or version not in ("HTTP/1.0", "HTTP/1.1"):
        raise ValueError("service route")
    kind, index, path = found.groups()
    if kind == "remote":
        if not path.startswith("/v1/"):
            raise ValueError("service path")
        path = path[3:]
        valid = re.fullmatch(r"/(?:capabilities|(?:uploads|jobs)(?:/[A-Za-z0-9_-]+(?:/(?:probe|complete|outputs|result)(?:/[A-Za-z0-9_-]+)?)?)?)", path)
    else:
        valid = path in ("/speech/limits", "/speech/transcriptions")
    destinations = service.get(kind, "").split()
    if not valid or int(index) >= len(destinations) or method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"):
        raise ValueError("service path")
    return kind, path, destinations[int(index)]


def service_headers(raw):
    headers = {}
    for line in raw[1:-2]:
        name, _, value = line.partition(b":")
        key = name.lower()
        if key in headers or key == b"transfer-encoding":
            raise ValueError("service header")
        headers[key] = value.strip()
    length = headers.get(b"content-length", b"0")
    if not length.isdigit() or len(length) > 10 or int(length) > (2 << 30) + (1 << 20):
        raise ValueError("service length")
    permitted = {b"content-length", b"content-type", b"content-range", b"range", b"accept", b"upload-offset",
                 b"upload-length", b"if-match", b"idempotency-key"}
    fields = b"".join(k + b": " + v + b"\r\n" for k, v in headers.items() if k in permitted)
    return fields, int(length), headers.get(b"expect", b"").lower() == b"100-continue"


def proxy_headers(raw):
    headers = [line for line in raw[1:-2]
               if line.partition(b":")[0].lower() not in
               (b"host", b"connection", b"proxy-connection", b"proxy-authorization")]
    return b"\r\n".join(headers + [b"", b""])
