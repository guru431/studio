"""Допуск каналов медиапосредника, выбранная сборка и конфигурация загрузок."""
from .reference_broker_policy import broker_admission, broker_proxy_steps, broker_worker_packet
from .reference_broker_wire import proxy_packet, socks_packets, worker_credential
from .reference_media_broker import broker_request


class BrokerBody:
    def __init__(self, length):
        self.remaining = length

    def __iter__(self):
        return self

    def __next__(self):
        if not self.remaining:
            raise StopIteration
        size = min(self.remaining, 65536)
        self.remaining -= size
        return size


def broker_client(clients, task):
    if len(clients) >= 52:
        return False
    clients.add(task)
    return True


def broker_open(identity, allowed, policy, task, tunnels):
    token, response, tunnel = broker_admission(identity, allowed, policy, len(tunnels))
    if response is None:
        tunnels[task] = token
    return token, response, tunnel


def broker_finish(clients, tunnels, task):
    clients.discard(task)
    tunnels.pop(task, None)


def broker_forward(header, mode, allowed, ports):
    raw = header.split(b"\r\n")
    method, destination, http = broker_request(raw)
    if mode == "S":
        return raw
    return proxy_packet(method, destination, http, raw, allowed, ports)


def broker_outbound(header, name, key, compare):
    credential = worker_credential(header)
    service = credential is not None
    if service and not compare(credential, b"Bearer " + key.encode("ascii")):
        return None
    return broker_worker_packet(b"S" if service else b"P", name, header)


def broker_socks(proxy, host, port):
    first, auth, connect = socks_packets(proxy, host, port)
    return broker_proxy_steps(first, auth, connect), connect


class ApprovedTool:
    def __init__(self):
        self.next_check = 0.
        self.selected = None

    def select(self, default, refresh, now, lifetime, verify, directory):
        if refresh or now >= self.next_check:
            try:
                self.selected = verify(directory)
            except (OSError, ValueError):
                self.selected = None
            self.next_check = now + lifetime
        return self.selected or default


def media_cookie_query(uid, action, value=None):
    key = f"youtube_cookies:{uid}"
    if action == "save":
        return ("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
    if action == "remove":
        return "DELETE FROM settings WHERE key=?", (key,)
    if action == "read":
        return "SELECT value FROM settings WHERE key=?", (key,)
    raise ValueError("cookie action")
