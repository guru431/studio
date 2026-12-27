"""Only the Studio process has network access. The media worker reaches this broker over a Unix socket."""
import asyncio
import contextlib
import hmac
from dataclasses import dataclass
import socket
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from public_address import public_ip
from studio_native import core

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


target = core.broker_target


async def addresses(host, port, *, public):
    result = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return core.broker_ips(result, public, public_ip)


async def connect(host, port, *, public, tls=False):
    for address in await addresses(host, port, public=public):
        try:
            return await asyncio.wait_for(asyncio.open_connection(
                address, port, ssl=(tls if isinstance(tls, ssl.SSLContext) else ssl.create_default_context()) if tls else None,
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
    parts, port_of_proxy = core.broker_endpoint(proxy.url)
    reader, writer = await connect_proxy(proxy, parts, port_of_proxy)
    try:
        if parts.scheme in ("http", "https"):
            writer.write(core.proxy_connect(parts, host, port))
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
    first, auth, connect = core.socks_packets(proxy, host, port)
    writer.write(first)
    await writer.drain()
    if connect is None:
        if (await reader.readexactly(8))[:2] != b"\x00\x5a":
            raise ValueError("SOCKS4 proxy")
        return
    if await reader.readexactly(2) != b"\x05" + first[-1:]:
        raise ValueError("SOCKS5 proxy")
    if auth is not None:
        writer.write(auth)
        await writer.drain()
        if await reader.readexactly(2) != b"\x01\x00":
            raise ValueError("SOCKS5 credentials")
    writer.write(connect)
    await writer.drain()
    length = core.socks_reply(await reader.readexactly(4))
    if length is None:
        length = (await reader.readexactly(1))[0]
    await reader.readexactly(length + 2)


async def service_request(raw, service, reader, writer):
    """Передать один HTTP-запрос локального клиента на выбранный сервер с ключом этого задания."""
    host, port, tls, pin, length, expect, packet = core.service_packet(raw, service)
    if pin:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.check_hostname = False
        tls.verify_mode = ssl.CERT_NONE  # SPKI проверяется до передачи заголовков и тела.
    remote, upstream = await connect(host, port, public=False, tls=tls)
    try:
        if pin:
            peer = upstream.get_extra_info("ssl_object").getpeercert(binary_form=True)
            key = x509.load_der_x509_certificate(peer).public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            actual = core.base64_text(core.sha256_bytes(key))
            if not hmac.compare_digest(actual, pin[8:]):
                raise ValueError("service pin")
        upstream.write(packet)
        await upstream.drain()
        if expect:
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            await writer.drain()

        async def send_body():
            remaining = length
            while remaining:
                data = await reader.readexactly(min(remaining, 65536))
                upstream.write(data)
                await upstream.drain()
                remaining -= len(data)

        upload = asyncio.create_task(send_body())
        download = asyncio.create_task(relay(remote, writer))
        try:
            done, _ = await asyncio.wait((upload, download), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            await download
        finally:
            upload.cancel()
            download.cancel()
            await asyncio.gather(upload, download, return_exceptions=True)
    finally:
        upstream.close()


class Broker:
    def __init__(self, socket, policy, *, job_allowed=None):
        self.socket, self.policy = socket, policy
        self.server = None
        self.clients = set()
        self.tunnels = {}
        self.job_allowed = job_allowed

    async def start(self):
        self.loop = asyncio.get_running_loop()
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
        self.loop.call_soon_threadsafe(self._cancel_tunnels, token)

    def _cancel_tunnels(self, token):
        for task, job in self.tunnels.items():
            if job == token:
                task.cancel()

    async def accept(self, reader, writer):
        if len(self.clients) >= 52:  # Ещё четыре места для коротких запросов A и C.
            writer.close()
            return
        task = asyncio.current_task()
        self.clients.add(task)
        upstream_writer = None
        try:
            async with asyncio.timeout(30) as admission:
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
                    counts = core.broker_counts(service)
                    writer.write(core.json_encode(counts).encode("ascii"))
                    await writer.drain()
                    return
                if mode not in ("P", "S"):
                    raise ValueError("mode")
                if len(self.tunnels) >= 48:
                    writer.write(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    await writer.drain()
                    return
                self.tunnels[task] = token
                raw = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")
                method, destination, http = core.broker_request(raw)
                if mode == "S":
                    admission.reschedule(asyncio.get_running_loop().time() + 1800)
                    await service_request(raw, service, reader, writer)
                    return
                host, port, packet = core.proxy_packet(method, destination, http, raw, allowed, DOWNLOAD_PORTS)
                self.policy(token)
                if proxy:
                    # A hostname here would allow the proxy to resolve a different destination.
                    ip = (await addresses(host, port, public=True))[0]
                    upstream_reader, upstream_writer = await via_proxy(proxy, ip, port)
                else:
                    upstream_reader, upstream_writer = await connect(host, port, public=allowed is None)
                if packet is None:
                    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                    await writer.drain()
                else:
                    upstream_writer.write(packet)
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
