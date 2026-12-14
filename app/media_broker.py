"""Only the Studio process has network access. The media worker reaches this broker over a Unix socket."""
import asyncio
import base64
import contextlib
from dataclasses import dataclass
import ipaddress
import json
import socket
import ssl
from urllib.parse import unquote, urlsplit

from public_address import public_ip

HEADERS = 16384
DOWNLOAD_PORTS = {80, 443}


@dataclass(frozen=True)
class Proxy:
    url: str
    configured: bool = False
    relay: str = ""


async def relay(left, right):
    while chunk := await left.read(65536):
        right.write(chunk)
        await right.drain()
    if right.can_write_eof():
        right.write_eof()


async def exchange(left, left_writer, right, right_writer):
    upload = asyncio.create_task(relay(left, right_writer))
    download = asyncio.create_task(relay(right, left_writer))
    try:
        done, _ = await asyncio.wait((upload, download), return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        if download not in done:
            await download
    finally:
        for task in (upload, download):
            task.cancel()
        await asyncio.gather(upload, download, return_exceptions=True)


def target(raw, scheme):
    parts = urlsplit(raw if scheme is None else f"{scheme}://{raw}")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.fragment:
        raise ValueError("target")
    host = parts.hostname.encode("idna").decode("ascii")
    if any(c.isspace() or c in "/\\%?#" for c in host):
        raise ValueError("host")
    port = parts.port
    if port == 0:
        raise ValueError("port")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return parts, host, port


async def addresses(host, port, *, public):
    result = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips = list(dict.fromkeys(record[4][0] for record in result))
    if not ips or (public and not all(public_ip(ip) for ip in ips)):
        raise ValueError("address")
    return ips


async def connect(host, port, *, public, tls=False):
    for address in await addresses(host, port, public=public):
        try:
            return await asyncio.wait_for(asyncio.open_connection(
                address, port, ssl=ssl.create_default_context() if tls else None,
                server_hostname=host if tls else None), 5)
        except OSError:
            continue
    raise OSError("connect")


async def connect_proxy(proxy, parts, port):
    tls = parts.scheme == "https"
    if not proxy.relay:
        return await connect(parts.hostname, port, public=not proxy.configured, tls=tls)
    # The relay receives a validated IP. HTTPS authenticates the selected proxy by its original hostname.
    relay = Proxy(proxy.relay, configured=True)
    for address in await addresses(parts.hostname, port, public=not proxy.configured):
        try:
            reader, writer = await via_proxy(relay, address, port)
        except (OSError, ValueError):
            continue
        try:
            if tls:
                await writer.start_tls(ssl.create_default_context(), server_hostname=parts.hostname,
                                       ssl_handshake_timeout=5)
        except BaseException as error:
            writer.close()
            if isinstance(error, OSError):
                continue
            raise
        return reader, writer
    raise OSError("connect")


async def via_proxy(proxy, host, port):
    parts = urlsplit(proxy.url)
    if parts.scheme not in ("http", "https", "socks4", "socks4a", "socks5", "socks5h") or not parts.hostname:
        raise ValueError("proxy")
    default_port = {"http": 80, "https": 443}.get(parts.scheme, 1080)
    port_of_proxy = parts.port if parts.port is not None else default_port
    if not port_of_proxy:
        raise ValueError("proxy port")
    reader, writer = await connect_proxy(proxy, parts, port_of_proxy)
    try:
        if parts.scheme in ("http", "https"):
            address = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            auth = b""
            if parts.username is not None:
                pair = unquote(parts.username) + ":" + unquote(parts.password or "")
                auth = b"Proxy-Authorization: Basic " + base64.b64encode(pair.encode()) + b"\r\n"
            writer.write(f"CONNECT {address} HTTP/1.1\r\nHost: {address}\r\n".encode() + auth + b"\r\n")
            await writer.drain()
            reply = await reader.readuntil(b"\r\n\r\n")
            if not reply.startswith((b"HTTP/1.1 200 ", b"HTTP/1.0 200 ")):
                raise ValueError("upstream proxy")
        else:
            await socks_proxy(reader, writer, parts, host, port)
        return reader, writer
    except BaseException:
        writer.close()
        raise


async def socks_proxy(reader, writer, proxy, host, port):
    ip = ipaddress.ip_address(host)
    port_bytes = port.to_bytes(2, "big")
    username = unquote(proxy.username or "").encode()
    password = unquote(proxy.password or "").encode()
    if proxy.scheme.startswith("socks4"):
        if ip.version != 4 or b"\0" in username:
            raise ValueError("SOCKS4 destination")
        writer.write(b"\x04\x01" + port_bytes + ip.packed + username + b"\0")
        await writer.drain()
        if (await reader.readexactly(8))[:2] != b"\x00\x5a":
            raise ValueError("SOCKS4 proxy")
        return
    method = b"\x02" if proxy.username is not None else b"\x00"
    writer.write(b"\x05\x01" + method)
    await writer.drain()
    if await reader.readexactly(2) != b"\x05" + method:
        raise ValueError("SOCKS5 proxy")
    if method == b"\x02":
        writer.write(b"\x01" + bytes([len(username)]) + username + bytes([len(password)]) + password)
        await writer.drain()
        if await reader.readexactly(2) != b"\x01\x00":
            raise ValueError("SOCKS5 credentials")
    writer.write(b"\x05\x01\x00" + (b"\x01" if ip.version == 4 else b"\x04") + ip.packed + port_bytes)
    await writer.drain()
    version, status, _, address_type = await reader.readexactly(4)
    if version != 5 or status != 0:
        raise ValueError("SOCKS5 connection")
    length = {1: 4, 4: 16}.get(address_type)
    if address_type == 3:
        length = (await reader.readexactly(1))[0]
    if length is None:
        raise ValueError("SOCKS5 address")
    await reader.readexactly(length + 2)


class Broker:
    def __init__(self, socket, policy, *, job_allowed=None):
        self.socket, self.policy = socket, policy
        self.server = None
        self.clients = set()
        self.tunnels = {}
        self.job_allowed = job_allowed

    async def start(self):
        self.server = await asyncio.start_unix_server(self.accept, path=self.socket, limit=HEADERS)
        self.socket.chmod(0o600)

    async def close(self):
        self.server.close()
        for task in self.clients.copy():
            task.cancel()
        await asyncio.gather(*self.clients, return_exceptions=True)
        await self.server.wait_closed()
        self.socket.unlink(missing_ok=True)

    def cancel(self, token):
        for task, job in self.tunnels.items():
            if job == token:
                task.cancel()

    async def accept(self, reader, writer):
        if len(self.clients) >= 48:
            writer.close()
            return
        task = asyncio.current_task()
        self.clients.add(task)
        upstream_writer = None
        try:
            async with asyncio.timeout(30):
                identity = (await reader.readexactly(33)).decode("ascii")
                # The worker identifies the job before any HTTP bytes. Only its own control
                # connection may request service configuration for the running job.
                mode, token = identity[0], identity[1:]
                if mode == "A" and self.job_allowed is not None:
                    writer.write(b"1" if self.job_allowed(token) else b"0")
                    await writer.drain()
                    return
                allowed, proxy, service = self.policy(token)
                if mode == "C":
                    writer.write(json.dumps(service).encode("ascii"))
                    await writer.drain()
                    return
                if mode != "P":
                    raise ValueError("mode")
                self.tunnels[task] = token
                raw = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
                method, destination, http = raw[0].decode("ascii").split()
                if not method.isalpha() or http not in ("HTTP/1.0", "HTTP/1.1"):
                    raise ValueError("request")
                tunnel = method == "CONNECT"
                parts, host, port = target(destination, "https" if tunnel else None)
                if tunnel and (parts.path or parts.query):
                    raise ValueError("tunnel")
                if not tunnel and parts.scheme != "http":
                    raise ValueError("proxy scheme")
                if allowed is None and port not in DOWNLOAD_PORTS:
                    raise ValueError("download port")
                if allowed is not None and (host, port) not in allowed:
                    raise ValueError("service")
                self.policy(token)
                if proxy:
                    # A hostname here would allow the proxy to resolve a different destination.
                    ip = (await addresses(host, port, public=True))[0]
                    upstream_reader, upstream_writer = await via_proxy(proxy, ip, port)
                else:
                    upstream_reader, upstream_writer = await connect(host, port, public=allowed is None)
                if tunnel:
                    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    await writer.drain()
                else:
                    path = parts.path or "/"
                    if parts.query:
                        path += "?" + parts.query
                    headers = [line for line in raw[1:-2]
                               if line.partition(b":")[0].lower() not in
                               (b"host", b"connection", b"proxy-connection", b"proxy-authorization")]
                    upstream_writer.write(f"{method} {path} {http}\r\nHost: {parts.netloc}\r\n".encode("ascii")
                                          + b"Connection: close\r\n" + b"\r\n".join(headers + [b"", b""]))
                    await upstream_writer.drain()
            async with asyncio.timeout(1800):
                await exchange(reader, writer, upstream_reader, upstream_writer)
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            if upstream_writer is None:
                with contextlib.suppress(OSError):
                    writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    await writer.drain()
        finally:
            if upstream_writer is not None:
                upstream_writer.close()
            writer.close()
            self.clients.discard(task)
            self.tunnels.pop(task, None)
