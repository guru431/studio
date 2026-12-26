"""Поля URL и допустимые адреса Web Push."""
import base64
from urllib.parse import urlsplit


def url64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unurl64(text):
    t = text.rstrip("=")
    return base64.b64decode(t.replace("-", "+").replace("_", "/") + "=" * (-len(t) % 4), validate=True)


def push_target(endpoint, maximum, hosts):
    if not isinstance(endpoint, str) or len(endpoint) > maximum or any(c <= " " or c == "\x7f" for c in endpoint):
        return False
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError:
        return False
    host = parts.hostname or ""
    if parts.scheme != "https" or port is not None or parts.netloc.lower() != host:
        return False
    return any(host.endswith(h) and len(host) > len(h) if h.startswith(".") else host == h for h in hosts)
