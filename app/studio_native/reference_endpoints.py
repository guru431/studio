"""Адреса подключений, заголовки и диагностика отказа до отправки."""
import ipaddress
import re

NAME_RE = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")


def upstream_words(name, reason, changed, route, deleted):
    if changed:
        if route:
            return f"маршрут подключения «{name}» через Cleaner изменился — данные не отправлены, запустите заново"
        return (f"подключение «{name}» удалено из профиля" if deleted
                else f"подключение «{name}» изменено — запустите заново")
    if reason == "token":
        return f"токен подключения «{name}» не удалось расшифровать — введите его заново"
    if reason == "cleaner":
        return f"подключение «{name}» идёт только через Cleaner — запрос провайдеру не отправлен"
    if reason == "internal":
        return f"имя адреса подключения «{name}» разрешается во внутренний адрес — сервер туда не ходит"
    return f"адрес подключения «{name}» убран из списка администратора"


def _endpoint_host(host: str) -> str:
    """Хост записи: IPv4, `[IPv6]` (сжатая форма) или DNS-имя (IDNA, нижний регистр); иначе
    ValueError. Имя сверяется с DNS на каждом запросе (`_pinned`): доверять ему можно, только
    проверив адреса, поэтому имя — только для https и только с публичными адресами."""
    if host.startswith("[") and host.endswith("]"):
        return f"[{ipaddress.IPv6Address(host[1:-1]).compressed}]"
    if re.fullmatch(r"[0-9.]+", host):
        return str(ipaddress.IPv4Address(host))
    try:
        name = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError(host) from None
    if not NAME_RE.fullmatch(name):
        raise ValueError(host)
    return name


def endpoint_entry(text: str) -> str:
    """`host:port` в нижнем регистре; порт 1–65535 обязателен; иначе ValueError."""
    host, sep, port = text.strip().lower().rpartition(":")
    if not sep or not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        raise ValueError(text)
    return f"{_endpoint_host(host)}:{int(port)}"


def endpoint_key(url, ports):
    if url.scheme not in ports or url.userinfo or not url.host:
        return None
    host = f"[{url.host}]" if ":" in url.host else url.host
    try:
        return endpoint_entry(f"{host}:{url.port or ports[url.scheme]}")
    except ValueError:
        return None


def endpoint_named(host):
    return bool(host) and ":" not in host and not re.fullmatch(r"[0-9.]+", host)


def host_header(url, ports):
    host = url.raw_host.decode("ascii")
    host = f"[{host}]" if ":" in host else host
    return host if url.port in (None, ports[url.scheme]) else f"{host}:{url.port}"


def cleaner_headers(fields, key, token, address, remote, hold, maximum):
    key_header, upstream_header, chat_header, hold_header = fields
    out = {key_header: key, "Authorization": f"Bearer {token}", upstream_header: address}
    if remote is not None:
        out[chat_header] = remote
    names = list(dict.fromkeys(hold))
    if len(names) > maximum:
        raise ValueError("hold_tools")
    if names:
        out[hold_header] = ",".join(names)
    return out


def api_root(conn):
    if conn.cleaner:
        return conn.base_url + "/api/v1"
    return conn.base_url + ("/v1" if conn.kind == "srvllm" or conn.s06 else "")
